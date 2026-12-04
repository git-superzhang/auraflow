"""VectorIndex 抽象接口与 Numpy 后端实现。
依赖：numpy（必需）；hnswlib / faiss 为可选依赖，P4 再接入。
关系：由 vector_layer 持有；向量真相源是 vector_store.emb_index.json，ANN 文件只是可丢弃缓存。
"""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np

try:  # 可选依赖：未安装时仍可用 numpy 后端
    import hnswlib
except ImportError:  # pragma: no cover - 环境相关
    hnswlib = None

DEFAULT_DIM = 1024

_SEP = "\x1f"
# 小矩阵分块可避免部分 OpenBLAS 在 10k×1024 GEMV 上的多线程调度抖动；
# 每块约 128k 个 float，仅改变逐行点积的调度，不改变候选范围或排序规则。
_DOT_CHUNK_ELEMENTS = 128 * 1024


def _encode_task_key(tenant: str, task: str) -> str:
    """把 (tenant, task) 编码成缓存文件里的稳定字符串键。"""
    return f"{tenant}{_SEP}{task}"


def _decode_task_key(value: object) -> TaskKey:
    """兼容旧缓存：无分隔符的键视为 default 租户。"""
    text = str(value)
    tenant, sep, task = text.partition(_SEP)
    return (tenant, task) if sep else ("default", text)


TaskKey = tuple[str, str]  # (tenant, task)


@dataclass(frozen=True)
class IndexItem:
    """一条可入索引的向量样本；tenant + task 共同决定隔离命名空间。"""

    id: str
    task: str
    label: str
    vector: Sequence[float]
    protected: bool = False
    source: str = "auto"
    tenant: str = "default"


@dataclass(frozen=True)
class Neighbor:
    """一次检索命中的邻居。"""

    id: str
    label: str
    sim: float


class VectorIndex(ABC):
    """按 (tenant, task) 隔离的 top-k 相似检索抽象。"""

    dim: int = DEFAULT_DIM

    @abstractmethod
    def build(self, items: list[IndexItem], task_ids: dict[TaskKey, int]) -> None:
        """全量重建索引。"""

    @abstractmethod
    def add(self, items: list[IndexItem], task_ids: dict[TaskKey, int]) -> None:
        """增量追加样本（同 id 幂等跳过）。"""

    @abstractmethod
    def remove(self, ids: list[str]) -> None:
        """按 id 删除样本。"""

    @abstractmethod
    def query(
        self, vector: Sequence[float], tenant: str, task: str, k: int
    ) -> list[Neighbor]:
        """按 (tenant, task) 过滤的 top-k 检索；无样本时返回空列表，绝不跨租户/task 返回。"""

    @abstractmethod
    def save_ann(self, path: Path) -> None:
        """把索引写成可丢弃缓存文件。"""

    @abstractmethod
    def load_ann(self, path: Path) -> None:
        """从缓存文件恢复索引；失败由调用方删除缓存后重建。"""


class NumpyIndex(VectorIndex):
    """精确暴力检索后端：零重型依赖，作为默认兜底与单测基线。"""

    def __init__(self, dim: int = DEFAULT_DIM) -> None:
        self.dim = int(dim)
        self._mat = np.zeros((0, self.dim), dtype=np.float32)
        self._ids: list[str] = []
        self._labels: list[str] = []
        self._tasks = np.zeros(0, dtype=np.int32)
        self._protected = np.zeros(0, dtype=bool)
        self._task_ids: dict[TaskKey, int] = {}
        self._task_rows: dict[int, np.ndarray] = {}
        self._task_vectors: dict[int, np.ndarray] = {}
        self._row: dict[str, int] = {}

    # ---- 写入 ----

    def build(self, items: list[IndexItem], task_ids: dict[TaskKey, int]) -> None:
        self._reset()
        self._task_ids = dict(task_ids)
        self.add(items, task_ids)

    def add(self, items: list[IndexItem], task_ids: dict[TaskKey, int]) -> None:
        self._task_ids.update(task_ids)
        fresh = [item for item in items if item.id not in self._row]  # 同 id 去重，保证回写幂等
        if not fresh:
            return

        start = len(self._ids)
        vectors = np.vstack([self._normalize(item.vector) for item in fresh])
        self._mat = vectors if self._mat.size == 0 else np.vstack([self._mat, vectors])
        self._ids.extend(item.id for item in fresh)
        self._labels.extend(item.label for item in fresh)
        task_arr = np.array(
            [self._task_ids[(item.tenant, item.task)] for item in fresh], dtype=np.int32
        )
        self._tasks = np.concatenate([self._tasks, task_arr])
        self._protected = np.concatenate(
            [self._protected, np.array([item.protected for item in fresh], dtype=bool)]
        )
        for offset, item in enumerate(fresh):
            self._row[item.id] = start + offset
        self._append_task_rows(task_arr, vectors, start)

    def remove(self, ids: list[str]) -> None:
        drop = {item_id for item_id in ids if item_id in self._row}
        if not drop:
            return
        keep = np.array([item_id not in drop for item_id in self._ids], dtype=bool)
        self._mat = self._mat[keep]
        self._ids = [item_id for item_id, alive in zip(self._ids, keep) if alive]
        self._labels = [label for label, alive in zip(self._labels, keep) if alive]
        self._tasks = self._tasks[keep]
        self._protected = self._protected[keep]
        self._row = {item_id: row for row, item_id in enumerate(self._ids)}
        self._rebuild_task_rows()

    # ---- 查询 ----

    def query(
        self, vector: Sequence[float], tenant: str, task: str, k: int
    ) -> list[Neighbor]:
        if k <= 0:
            return []
        task_id = self._task_ids.get((tenant, task))
        if task_id is None:
            return []
        key = int(task_id)
        rows = self._task_rows.get(key)
        task_mat = self._task_vectors.get(key)
        if rows is None or task_mat is None or task_mat.shape[0] == 0:
            return []

        query_vec = self._normalize(vector)
        # 用按 task 的连续子矩阵做矩阵乘，避免每次查询复制整表（10k×1024 拷贝约 12ms）
        sims = self._similarities(task_mat, query_vec)  # 向量已归一化，点积即余弦相似度
        limit = min(k, int(sims.size))
        if limit < sims.size:
            candidates = np.argpartition(-sims, limit - 1)[:limit]
        else:
            candidates = np.arange(sims.size)
        ordered = candidates[np.argsort(-sims[candidates])]
        return [
            Neighbor(
                id=self._ids[int(rows[pos])],
                label=self._labels[int(rows[pos])],
                sim=float(sims[pos]),
            )
            for pos in ordered
        ]

    # ---- 缓存文件 ----

    def save_ann(self, path: Path) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        # 传文件句柄而非路径，避免 numpy 自动追加 .npz 导致缓存路径与配置不一致
        with open(path, "wb") as handle:
            np.savez(
                handle,
                vectors=self._mat,
                ids=np.array(self._ids, dtype=object),
                labels=np.array(self._labels, dtype=object),
                tasks=self._tasks,
                protected=self._protected,
                # numpy 会把 tuple 键展开成二维数组，统一编码成 "tenant\x1ftask" 字符串
                task_keys=np.array(
                    [_encode_task_key(*key) for key in self._task_ids], dtype=object
                ),
                task_vals=np.array(list(self._task_ids.values()), dtype=np.int32),
            )

    def load_ann(self, path: Path) -> None:
        with np.load(Path(path), allow_pickle=True) as data:
            mat = np.asarray(data["vectors"], dtype=np.float32)
            if mat.size and mat.shape[1] != self.dim:
                raise ValueError(f"缓存维度不一致：期望 {self.dim}，实际 {mat.shape[1]}")
            self._mat = mat.reshape(-1, self.dim)
            self._ids = [str(value) for value in data["ids"]]
            self._labels = [str(value) for value in data["labels"]]
            self._tasks = np.asarray(data["tasks"], dtype=np.int32).reshape(-1)
            self._protected = np.asarray(data["protected"], dtype=bool).reshape(-1)
            self._task_ids = {
                _decode_task_key(key): int(value)
                for key, value in zip(data["task_keys"], data["task_vals"])
            }
        self._row = {item_id: row for row, item_id in enumerate(self._ids)}
        self._rebuild_task_rows()

    # ---- 内部 ----

    def _reset(self) -> None:
        self._mat = np.zeros((0, self.dim), dtype=np.float32)
        self._ids = []
        self._labels = []
        self._tasks = np.zeros(0, dtype=np.int32)
        self._protected = np.zeros(0, dtype=bool)
        self._task_ids = {}
        self._task_rows = {}
        self._task_vectors = {}
        self._row = {}

    def _normalize(self, vector: Sequence[float]) -> np.ndarray:
        arr = np.asarray(vector, dtype=np.float32).reshape(-1)
        if arr.size != self.dim:
            raise ValueError(f"向量维度不一致：期望 {self.dim}，实际 {arr.size}")
        norm = float(np.linalg.norm(arr))
        return arr / norm if norm > 0.0 else arr

    @staticmethod
    def _similarities(task_mat: np.ndarray, query_vec: np.ndarray) -> np.ndarray:
        chunk_rows = max(1, _DOT_CHUNK_ELEMENTS // max(1, task_mat.shape[1]))
        if task_mat.shape[0] <= chunk_rows:
            return task_mat @ query_vec
        # 分块写入预分配结果，避免多个临时数组及全表 BLAS 线程同步长尾。
        sims = np.empty(task_mat.shape[0], dtype=np.float32)
        for start in range(0, task_mat.shape[0], chunk_rows):
            end = min(start + chunk_rows, task_mat.shape[0])
            np.dot(task_mat[start:end], query_vec, out=sims[start:end])
        return sims

    def _append_task_rows(
        self, task_arr: np.ndarray, vectors: np.ndarray, start: int
    ) -> None:
        rows_all = np.arange(start, start + int(task_arr.size))
        for task_id in np.unique(task_arr):
            mask = task_arr == task_id
            rows = rows_all[mask]
            key = int(task_id)
            existing_rows = self._task_rows.get(key)
            self._task_rows[key] = (
                rows if existing_rows is None else np.concatenate([existing_rows, rows])
            )
            chunk = vectors[mask]
            existing_vectors = self._task_vectors.get(key)
            self._task_vectors[key] = (
                chunk if existing_vectors is None else np.vstack([existing_vectors, chunk])
            )

    def _rebuild_task_rows(self) -> None:
        self._task_rows = {}
        self._task_vectors = {}
        for task_id in np.unique(self._tasks):
            key = int(task_id)
            rows = np.nonzero(self._tasks == task_id)[0]
            self._task_rows[key] = rows
            self._task_vectors[key] = self._mat[rows]


class HnswIndex(VectorIndex):
    """HNSW 近似检索：单图 + 行号即元素 id，filter 回调按 task 隔离（不退化全表扫描）。"""

    def __init__(
        self,
        dim: int = DEFAULT_DIM,
        *,
        m: int = 16,
        ef: int = 100,
        ef_construction: int = 200,
    ) -> None:
        if hnswlib is None:
            raise ValueError("hnswlib 未安装，无法使用 hnswlib 后端")
        self.dim = int(dim)
        self.m = int(m)
        self.ef = int(ef)
        self.ef_construction = int(ef_construction)
        self._index: object | None = None
        self._ids: list[str] = []
        self._labels: list[str] = []
        self._tasks = np.zeros(0, dtype=np.int32)
        self._protected = np.zeros(0, dtype=bool)
        self._task_ids: dict[TaskKey, int] = {}
        self._row: dict[str, int] = {}

    def build(self, items: list[IndexItem], task_ids: dict[TaskKey, int]) -> None:
        self._reset()
        self._init_index(len(items))
        self._task_ids = dict(task_ids)
        self.add(items, task_ids)

    def add(self, items: list[IndexItem], task_ids: dict[TaskKey, int]) -> None:
        self._task_ids.update(task_ids)
        fresh = [item for item in items if item.id not in self._row]
        if not fresh:
            return
        if self._index is None:
            self._init_index(len(fresh))
        start = len(self._ids)
        assert self._index is not None
        if start + len(fresh) > self._index.get_max_elements():
            self._index.resize_index(start + len(fresh))

        vectors = np.vstack([self._normalize(item.vector) for item in fresh])
        rows = np.arange(start, start + len(fresh), dtype=np.uint64)
        self._index.add_items(vectors, rows)
        self._ids.extend(item.id for item in fresh)
        self._labels.extend(item.label for item in fresh)
        self._tasks = np.concatenate(
            [
                self._tasks,
                np.array(
                    [self._task_ids[(item.tenant, item.task)] for item in fresh],
                    dtype=np.int32,
                ),
            ]
        )
        self._protected = np.concatenate(
            [self._protected, np.array([item.protected for item in fresh], dtype=bool)]
        )
        for offset, item in enumerate(fresh):
            self._row[item.id] = start + offset

    def remove(self, ids: list[str]) -> None:
        if self._index is None:
            return
        for item_id in ids:
            row = self._row.pop(item_id, None)
            if row is not None:
                self._index.mark_deleted(row)

    def query(
        self, vector: Sequence[float], tenant: str, task: str, k: int
    ) -> list[Neighbor]:
        if k <= 0 or self._index is None:
            return []
        task_id = self._task_ids.get((tenant, task))
        if task_id is None:
            return []
        available = int(np.count_nonzero(self._tasks == task_id))
        limit = min(k, available)
        if limit <= 0:
            return []

        tasks = self._tasks

        def _belongs(element_id: int) -> bool:
            return int(tasks[int(element_id)]) == task_id

        query_vec = self._normalize(vector).reshape(1, -1)
        self._index.set_ef(max(self.ef, limit))
        while limit > 0:
            try:
                rows, distances = self._index.knn_query(query_vec, k=limit, filter=_belongs)
                break
            except RuntimeError:  # 过滤后可用结果不足，逐步降低 k
                limit -= 1
        else:
            return []

        return [
            Neighbor(
                id=self._ids[int(row)],
                label=self._labels[int(row)],
                sim=1.0 - float(distance),  # cosine 距离 → 余弦相似度
            )
            for row, distance in zip(rows[0], distances[0])
        ]

    def save_ann(self, path: Path) -> None:
        if self._index is None:
            return
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._index.save_index(str(path))
        Path(str(path) + ".meta.json").write_text(
            json.dumps(
                {
                    "ids": self._ids,
                    "labels": self._labels,
                    "tasks": self._tasks.tolist(),
                    "protected": self._protected.tolist(),
                    "task_ids": {
                        _encode_task_key(*key): value for key, value in self._task_ids.items()
                    },
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

    def load_ann(self, path: Path) -> None:
        path = Path(path)
        meta = json.loads(Path(str(path) + ".meta.json").read_text(encoding="utf-8"))
        self._index = hnswlib.Index(space="cosine", dim=self.dim)
        self._index.load_index(str(path))
        self._index.set_ef(self.ef)
        self._ids = [str(value) for value in meta["ids"]]
        self._labels = [str(value) for value in meta["labels"]]
        self._tasks = np.asarray(meta["tasks"], dtype=np.int32)
        self._protected = np.asarray(meta["protected"], dtype=bool)
        self._task_ids = {
            _decode_task_key(k): int(v) for k, v in meta["task_ids"].items()
        }
        self._row = {item_id: row for row, item_id in enumerate(self._ids)}

    def _reset(self) -> None:
        self._index = None
        self._ids = []
        self._labels = []
        self._tasks = np.zeros(0, dtype=np.int32)
        self._protected = np.zeros(0, dtype=bool)
        self._task_ids = {}
        self._row = {}

    def _init_index(self, capacity: int) -> None:
        self._index = hnswlib.Index(space="cosine", dim=self.dim)
        self._index.init_index(
            max_elements=max(int(capacity), 1),
            ef_construction=self.ef_construction,
            M=self.m,
        )
        self._index.set_ef(self.ef)

    def _normalize(self, vector: Sequence[float]) -> np.ndarray:
        arr = np.asarray(vector, dtype=np.float32).reshape(-1)
        if arr.size != self.dim:
            raise ValueError(f"向量维度不一致：期望 {self.dim}，实际 {arr.size}")
        norm = float(np.linalg.norm(arr))
        return arr / norm if norm > 0.0 else arr


def create_index(backend: str, dim: int = DEFAULT_DIM, **kwargs: object) -> VectorIndex:
    """按配置创建索引后端；numpy 零依赖，hnswlib 可选。"""
    name = (backend or "numpy").strip().lower()
    if name == "numpy":
        return NumpyIndex(dim)
    if name == "hnswlib":
        return HnswIndex(
            dim,
            m=int(kwargs.get("m", 16)),
            ef=int(kwargs.get("ef", 100)),
            ef_construction=int(kwargs.get("ef_construction", 200)),
        )
    raise ValueError(
        f"未支持的向量后端: {backend}（faiss 按 docs/03-模块/向量层.md §12 触发条件再接入）"
    )
