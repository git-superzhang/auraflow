"""静默信任验收：双门分类、即时 active、墓碑拦截、自动质检与观察期隔离。

依赖：临时 VectorStore + NumpyIndex + FakeEmbedder；不依赖真实 Ollama。
关系：对应本次状态翻转需求；P1/P2 回归见 test_vector_layer/router/writeback。
"""

from __future__ import annotations

import asyncio

import numpy as np

from app.config import Config
from app.infra.vector_index import create_index
from app.infra.vector_layer import VectorLayer
from app.infra.vector_store import VectorStore

TASK = "general_chat"
DIM = 4
VECTOR = [1.0, 0.0, 0.0, 0.0]


class FakeEmbedder:
    async def embed(self, texts: list[str], *, model: str | None = None) -> list[np.ndarray]:
        return [np.asarray(VECTOR, dtype=np.float32) for _ in texts]

    async def embed_query(self, text: str, *, model: str | None = None) -> np.ndarray:
        return (await self.embed([text], model=model))[0]

    async def embed_sample(self, text: str, *, model: str | None = None) -> np.ndarray:
        return (await self.embed([text], model=model))[0]


def _layer(tmp_path) -> tuple[VectorLayer, VectorStore]:
    cfg = Config()
    store = VectorStore(tmp_path / "vector", cfg)
    store.load()
    store.upsert_task(TASK, tenant="default", label_set=["chat", "code", "search"])
    layer = VectorLayer(FakeEmbedder(), store, create_index("numpy", DIM), cfg)
    asyncio.run(layer.ensure_index())
    return layer, store


def test_generative_override_enters_active_protected(tmp_path) -> None:
    layer, store = _layer(tmp_path)

    asyncio.run(
        layer.maybe_writeback(
            "这条问法模棱两可",
            {"intent": "chat", "confidence": 0.49, "probabilities": {"chat": 0.49, "code": 0.48}},
            "search",
            TASK,
        )
    )

    item = store.iter_items()[0]
    assert item["status"] == "active"
    assert item["protected"] is True
    assert item["source"] == "generative_override"
    assert item["label"] == "search"
    assert item["confirmations"] == 0


def test_low_margin_enters_active_without_todo_queue(tmp_path) -> None:
    layer, store = _layer(tmp_path)

    asyncio.run(
        layer.maybe_writeback(
            "五五开的问法",
            {"intent": "chat", "confidence": 0.51, "probabilities": {"chat": 0.51, "code": 0.49}},
            None,
            TASK,
        )
    )

    item = store.iter_items()[0]
    assert item["status"] == "active"
    assert item["source"] == "low_margin"
    assert item["weight"] == 2.0  # top1 0.51 < easy_floor 0.75
    assert item["confirmations"] == 0


def test_d1_high_enters_active(tmp_path) -> None:
    layer, store = _layer(tmp_path)

    asyncio.run(
        layer.maybe_writeback(
            "写一个排序算法",
            {"intent": "chat", "confidence": 0.85, "probabilities": {"chat": 0.85, "code": 0.10}},
            None,
            TASK,
        )
    )

    item = store.iter_items()[0]
    assert item["status"] == "active" and item["source"] == "d1_high"
    assert item["weight"] == 1.0


def test_noise_is_not_written(tmp_path) -> None:
    layer, store = _layer(tmp_path)

    asyncio.run(
        layer.maybe_writeback(
            "模棱两可",
            {"intent": "chat", "confidence": 0.45, "probabilities": {"chat": 0.45, "code": 0.30}},
            None,
            TASK,
        )
    )

    assert store.iter_items() == []


def test_tombstoned_text_never_revives(tmp_path) -> None:
    layer, store = _layer(tmp_path)
    asyncio.run(layer.writeback("新问题", "chat", {"chat": 0.9}, TASK))
    item = store.iter_items()[0]
    store.tombstone(item["id"])

    asyncio.run(layer.writeback("新问题", "chat", {"chat": 0.9}, TASK))

    assert len(store.iter_items()) == 1
    assert store.iter_items()[0]["status"] == "tombstone"
    assert store.is_tombstoned(item["text_hash"]) is True


def test_recheck_promotes_after_two_confirmations(tmp_path) -> None:
    layer, store = _layer(tmp_path)
    asyncio.run(layer.writeback("新问题", "code", {"code": 0.9}, TASK))
    item = store.iter_items()[0]

    async def agree(state: str, hint: str) -> str:
        assert hint == "code"
        return "code"

    layer.bind_recheck(agree)
    asyncio.run(layer._silent_recheck(item))
    asyncio.run(layer._silent_recheck(item))

    updated = store.iter_items()[0]
    assert updated["confirmations"] == 2
    assert updated["consistency"] == 1.0
    assert updated["protected"] is True
    assert any(entry["id"] == item["id"] for entry in store.list_overrides(TASK))


def test_observation_quarantines_low_consistency_and_hides_hit(tmp_path) -> None:
    layer, store = _layer(tmp_path)
    asyncio.run(layer.writeback("新问题", "code", {"code": 0.9}, TASK))
    item = store.iter_items()[0]
    # 模拟观察期内的低一致率样本
    item.update({"active_days": 1, "hit_count": 5, "consistency": 0.3})

    quarantined = layer.check_observation(TASK)

    assert quarantined == [item["id"]]
    assert store.iter_items()[0]["status"] == "quarantined"
    assert store.iter_items()[0]["quarantine_reason"] == "low_consistency"
    assert asyncio.run(layer.route("新问题", TASK)) is None


def test_recheck_mismatch_quarantines(tmp_path) -> None:
    layer, store = _layer(tmp_path)
    asyncio.run(layer.writeback("新问题", "code", {"code": 0.9}, TASK))
    item = store.iter_items()[0]

    async def disagree(state: str, hint: str) -> str:
        return "search"

    layer.bind_recheck(disagree)
    asyncio.run(layer._silent_recheck(item))

    updated = store.iter_items()[0]
    assert updated["status"] == "quarantined"
    assert updated["quarantine_reason"] == "auto_recheck: code→search"
    assert asyncio.run(layer.route("新问题", TASK)) is None
