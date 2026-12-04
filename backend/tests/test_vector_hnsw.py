"""P4 验收：Hnswlib 后端（召回≥95%、task 隔离、缓存往返、可插拔）。
依赖：hnswlib 可选依赖（缺失时整文件跳过）；numpy 对照。
关系：对应 docs/03-模块/向量层.md §4/§5 与 §11 P4；淘汰用例见 test_vector_prune.py。
"""

from __future__ import annotations

import numpy as np
import pytest

pytest.importorskip("hnswlib")

from app.infra.vector_index import HnswIndex, IndexItem, NumpyIndex, create_index

DIM = 64


def _clustered(
    rng: np.random.Generator,
    count: int,
    centers: int,
    sigma: float = 0.1,
    base: np.ndarray | None = None,
) -> np.ndarray:
    if base is None:
        base = rng.normal(size=(centers, DIM)).astype(np.float32)
    assignment = rng.integers(0, centers, size=count)
    vectors = base[assignment] + rng.normal(scale=sigma, size=(count, DIM)).astype(np.float32)
    return vectors / np.linalg.norm(vectors, axis=1, keepdims=True)


def _items(vectors: np.ndarray, task: str) -> list[IndexItem]:
    return [
        IndexItem(id=f"{task}-{index}", task=task, label="x", vector=vector)
        for index, vector in enumerate(vectors)
    ]


def _pair(seed: int = 7, count: int = 2000, centers: int = 20):
    rng = np.random.default_rng(seed)
    task_ids = {("default", "a"): 0, ("default", "b"): 1}
    base_a = rng.normal(size=(centers, DIM)).astype(np.float32)
    base_b = rng.normal(size=(centers, DIM)).astype(np.float32)
    items = _items(_clustered(rng, count, centers, base=base_a), "a") + _items(
        _clustered(rng, count // 2, centers, base=base_b), "b"
    )
    numpy_index = NumpyIndex(DIM)
    numpy_index.build(items, task_ids)
    hnsw_index = HnswIndex(DIM, m=16, ef=100)
    hnsw_index.build(items, task_ids)
    # 查询来自与索引同分布（同一批簇心），贴近线上「用户问题与样本同分布」场景
    return numpy_index, hnsw_index, _clustered(rng, 100, centers, base=base_a)


def test_recall_at_10_at_least_95_percent() -> None:
    numpy_index, hnsw_index, queries = _pair()
    recalls: list[float] = []
    top1_matches: list[bool] = []
    for query in queries:
        exact = [neighbor.id for neighbor in numpy_index.query(query, "default", "a", 10)]
        approx = [neighbor.id for neighbor in hnsw_index.query(query, "default", "a", 10)]
        recalls.append(len(set(exact) & set(approx)) / 10)
        top1_matches.append(bool(exact and approx and exact[0] == approx[0]))

    mean_recall = sum(recalls) / len(recalls)
    top1_rate = sum(top1_matches) / len(top1_matches)
    assert mean_recall >= 0.95, f"recall@10={mean_recall:.3f}"
    assert top1_rate >= 0.95, f"top1 agreement={top1_rate:.3f}"


def test_task_filter_never_crosses_tasks() -> None:
    _, hnsw_index, _ = _pair()
    query = _clustered(np.random.default_rng(9), 1, 20)[0]

    got = hnsw_index.query(query, "default", "b", 10)

    assert got and all(neighbor.id.startswith("b-") for neighbor in got)
    assert hnsw_index.query(query, "default", "missing", 5) == []


def test_save_load_roundtrip(tmp_path) -> None:
    _, hnsw_index, queries = _pair(count=300, centers=10)
    cache = tmp_path / "emb_index.bin"
    hnsw_index.save_ann(cache)

    restored = HnswIndex(DIM, m=16, ef=100)
    restored.load_ann(cache)

    for query in queries[:10]:
        expected = {neighbor.id for neighbor in hnsw_index.query(query, "default", "a", 10)}
        actual = {neighbor.id for neighbor in restored.query(query, "default", "a", 10)}
        assert actual == expected


def test_remove_excludes_deleted_sample() -> None:
    rng = np.random.default_rng(3)
    items = _items(_clustered(rng, 80, 5), "a")
    index = HnswIndex(DIM, m=16, ef=100)
    index.build(items, {("default", "a"): 0})

    index.remove([items[0].id])

    returned = [neighbor.id for neighbor in index.query(items[0].vector, "default", "a", 10)]
    assert items[0].id not in returned


def test_create_index_hnswlib() -> None:
    index = create_index("hnswlib", DIM, m=16, ef=100, ef_construction=200)
    assert isinstance(index, HnswIndex)
