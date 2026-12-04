"""P4 验收：价值评分、单 task/全局上限淘汰、protected 不淘汰、pending 延后。
依赖：临时 VectorStore（JSON）；不涉及数据库与真实索引。
关系：对应 docs/03-模块/向量层.md §8 与 §11 P4；HNSW 后端见 test_vector_hnsw.py。
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import numpy as np
import pytest

from app.config import Config
from app.infra.vector_index import create_index
from app.infra.vector_layer import VectorLayer
from app.infra.vector_store import VectorStore

TASK = "general_chat"


def _store(tmp_path, cfg: Config, *, max_samples: int | None = None) -> VectorStore:
    store = VectorStore(tmp_path / "vector", cfg)
    store.load()
    store.upsert_task(TASK, tenant="default", label_set=["chat"], max_samples=max_samples)
    return store


def _add(
    store: VectorStore,
    index: int,
    *,
    task: str = TASK,
    hits: int = 0,
    protected: bool = False,
    status: str = "active",
    last_hit: str | None = None,
) -> None:
    item = {
        "id": f"i{index}",
        "task": task,
        "text": f"t{index}",
        "text_hash": f"h-{task}-{index}",
        "label": "chat",
        "vector": [1.0, 0.0],
        "protected": protected,
        "status": status,
        "hit_count": hits,
        "created_at": f"2026-01-{index + 1:02d}T00:00:00Z",
    }
    if last_hit:
        item["last_hit_at"] = last_hit
    store.append(item, status=status)


def test_value_decays_with_half_life(tmp_path) -> None:
    cfg = Config()
    store = _store(tmp_path, cfg)
    now = datetime(2026, 11, 29, tzinfo=timezone.utc)

    old = {"hit_count": 10, "last_hit_at": "2026-11-22T00:00:00Z"}  # 7 天前
    fresh = {"hit_count": 10, "last_hit_at": "2026-11-29T00:00:00Z"}

    assert store.value(old, now) == pytest.approx(5.0)  # 半衰期 7 天
    assert store.value(fresh, now) == pytest.approx(10.0)


def test_prune_task_limit_keeps_protected_and_evicts_quarantined_first(tmp_path) -> None:
    cfg = Config()
    store = _store(tmp_path, cfg, max_samples=5)
    recent = "2026-11-29T00:00:00Z"
    _add(store, 0, hits=0, status="quarantined", last_hit=recent)  # 隔离样本优先淘汰
    for index in range(1, 6):
        _add(store, index, hits=index, last_hit=recent)
    _add(store, 6, protected=True)
    _add(store, 7, protected=True)

    evicted = store.prune(TASK)

    assert set(evicted) == {"i0", "i1", "i2"}
    assert "i3" not in evicted
    assert "i6" not in evicted and "i7" not in evicted  # protected 永不淘汰
    assert len(store.iter_items()) == 5


def test_protected_samples_are_never_evicted(tmp_path) -> None:
    cfg = Config()
    store = _store(tmp_path, cfg, max_samples=3)
    for index in range(5):
        _add(store, index, protected=True)

    assert store.prune(TASK) == []
    assert len(store.iter_items()) == 5  # 保护样本超限也不淘汰、不报错


def test_global_limit_evicts_across_tasks(tmp_path) -> None:
    cfg = Config()
    store = _store(tmp_path, cfg)
    store._registry["global_max_samples"] = 4
    store.upsert_task("doc_qa", tenant="default", label_set=["chat"], max_samples=100)
    recent = "2026-11-29T00:00:00Z"
    for index in range(3):
        _add(store, index, hits=index + 1, last_hit=recent)
    for index in range(3):
        _add(store, 10 + index, task="doc_qa", hits=index + 1, last_hit=recent)

    evicted = store.prune(TASK)

    assert len(evicted) == 2
    assert len(store.iter_items()) == 4


def test_bump_hit_increments_counter(tmp_path) -> None:
    cfg = Config()
    store = _store(tmp_path, cfg)
    _add(store, 0)

    store.bump_hit(["i0"])
    store.bump_hit(["i0"])

    item = store.iter_items()[0]
    assert item["hit_count"] == 2
    assert item["last_hit_at"] is not None


class _FixedEmbedder:
    async def embed(self, texts: list[str], *, model: str | None = None) -> list[np.ndarray]:
        return [np.asarray([1.0, 0.0], dtype=np.float32) for _ in texts]

    async def embed_query(self, text: str, *, model: str | None = None) -> np.ndarray:
        return (await self.embed([text], model=model))[0]

    async def embed_sample(self, text: str, *, model: str | None = None) -> np.ndarray:
        return (await self.embed([text], model=model))[0]


def test_writeback_auto_prunes_over_limit(tmp_path) -> None:
    cfg = Config()
    store = _store(tmp_path, cfg, max_samples=2)
    layer = VectorLayer(_FixedEmbedder(), store, create_index("numpy", 2), cfg)
    asyncio.run(layer.ensure_index())

    for index in range(3):
        asyncio.run(layer.writeback(f"新问题-{index}", "chat", {"chat": 0.9}, TASK))

    assert len(store.iter_items()) == 2  # 超限自动淘汰，不报错
