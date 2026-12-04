"""回写验收：双门信任链、active 即时可命中、去重、supersede、失败静默。

依赖：StubLayer 验证 RouterService 调度；真实 VectorLayer 验证落盘与检索。
关系：替代旧 pending/confirmed 流程；自动质检见 test_vector_recheck.py。
"""

from __future__ import annotations

import asyncio
import hashlib
import time
from typing import Any

import numpy as np
import pytest

from app.config import Config
from app.infra import intent_router
from app.infra.router_service import RouterService
from app.infra.vector_index import create_index
from app.infra.vector_layer import VectorLayer
from app.infra.vector_store import VectorStore
from app.schemas.settings import RouterSettings

TASK = "general_chat"
DIM = 4


class SettingsStub:
    def __init__(self, **overrides: Any) -> None:
        from types import SimpleNamespace

        self.model = SimpleNamespace(
            decision=SimpleNamespace(primary="fake-decision"),
            reasoning=SimpleNamespace(primary="fake-reasoning"),
        )
        self.router = RouterSettings(**overrides)


class _Gateway:
    verifier = None

    async def decision(self, target, state, *, labels=None, timeout_s=120.0, options_override=None):
        return {"intent": "chat", "confidence": 0.8, "probabilities": {}, "fallback": False}


class WritebackStub:
    """只关心回写调度：route always miss，maybe_writeback 记录调用。"""

    def __init__(self, delay: float = 0.0) -> None:
        self.delay = delay
        self.calls: list[tuple[str, str, str | None, str]] = []
        self.finished = False

    async def route(
        self, state: str, task: str, tenant: str | None = None
    ) -> None:
        return None

    async def maybe_writeback(
        self,
        state: str,
        base: dict[str, float],
        generative: str | None,
        task: str,
        tenant: str | None = None,
    ) -> None:
        if self.delay:
            await asyncio.sleep(self.delay)
        self.calls.append((state, str(base.get("intent", "")), generative, task))
        self.finished = True


class FakeEmbedder:
    def __init__(self, mapping: dict[str, list[float]]) -> None:
        self.mapping = {text: np.asarray(vec, dtype=np.float32) for text, vec in mapping.items()}
        self.fail: Exception | None = None

    async def embed(self, texts: list[str], *, model: str | None = None) -> list[np.ndarray]:
        if self.fail is not None:
            raise self.fail
        return [self.mapping[text] for text in texts]

    async def embed_query(self, text: str, *, model: str | None = None) -> np.ndarray:
        return (await self.embed([text], model=model))[0]

    async def embed_sample(self, text: str, *, model: str | None = None) -> np.ndarray:
        return (await self.embed([text], model=model))[0]


def _install_d1(
    monkeypatch: pytest.MonkeyPatch,
    probabilities: dict[str, float],
    *,
    intent: str = "chat",
    confidence: float = 0.9,
    fallback: bool = False,
) -> None:
    async def fake_decision(self, target, state, **kw) -> dict[str, Any]:
        return {
            "intent": intent,
            "confidence": confidence,
            "probabilities": probabilities,
            "fallback": fallback,
        }

    monkeypatch.setattr(_Gateway, "decision", fake_decision)


def _real_layer(tmp_path) -> tuple[VectorLayer, VectorStore, FakeEmbedder]:
    cfg = Config()
    store = VectorStore(tmp_path / "vector", cfg)
    store.load()
    store.upsert_task(TASK, tenant="default", label_set=["chat", "code", "search"])
    embedder = FakeEmbedder({"新问题": [1.0, 0.0, 0.0, 0.0]})
    layer = VectorLayer(embedder, store, create_index("numpy", DIM), cfg)
    asyncio.run(layer.ensure_index())
    return layer, store, embedder


def test_router_schedules_writeback_with_generative_none(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_d1(monkeypatch, {"chat": 0.9, "search": 0.05})
    layer = WritebackStub()
    service = RouterService(_Gateway(), settings_getter=lambda: SettingsStub(), vector_layer=layer)

    async def run() -> Any:
        result = await service.route("写个快照")
        await asyncio.sleep(0.01)
        return result

    result = asyncio.run(run())

    assert result.source == "decision"
    assert layer.calls == [("写个快照", "chat", None, TASK)]


def test_d1router_fallback_is_not_written_back(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_d1(monkeypatch, {"chat": 0.9, "search": 0.05}, fallback=True, confidence=0.0)
    layer = WritebackStub()
    service = RouterService(_Gateway(), settings_getter=lambda: SettingsStub(), vector_layer=layer)

    async def run() -> None:
        await service.route("随便聊聊")
        await asyncio.sleep(0.01)

    asyncio.run(run())
    assert layer.calls == []


def test_writeback_is_non_blocking(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_d1(monkeypatch, {"chat": 0.9, "search": 0.05})
    layer = WritebackStub(delay=0.2)
    service = RouterService(_Gateway(), settings_getter=lambda: SettingsStub(), vector_layer=layer)

    async def run() -> float:
        started = time.perf_counter()
        await service.route("写个快照")
        elapsed = (time.perf_counter() - started) * 1000
        await asyncio.sleep(0.25)
        return elapsed

    elapsed = asyncio.run(run())

    assert elapsed < 50.0, f"回写阻塞了主请求：{elapsed:.2f}ms"
    assert layer.finished is True


def test_writeback_persists_active_sample(tmp_path) -> None:
    layer, store, _ = _real_layer(tmp_path)

    # 旧签名兼容：top1=0.9 ≥ conf_high → d1_high
    asyncio.run(layer.writeback("新问题", "code", {"code": 0.9}, TASK))

    text_hash = hashlib.sha256("新问题".encode("utf-8")).hexdigest()
    assert store.exists(text_hash)
    items = store.iter_items()
    assert len(items) == 1
    item = items[0]
    assert item["status"] == "active"
    assert item["source"] == "d1_high"
    assert item["protected"] is False
    assert item["weight"] == 1.0
    assert isinstance(item["vector"], str)  # base64(float32)

    # 追加一条正交噪声样本，构造 top2 以覆盖多候选判定路径
    store.append(
        {
            "id": "noise",
            "tenant": "default",
            "task": TASK,
            "text": "无关样本",
            "text_hash": "noise-hash",
            "label": "chat",
            "vector": [0.0, 1.0, 0.0, 0.0],
        }
    )
    asyncio.run(layer.ensure_index())

    hit = asyncio.run(layer.route("新问题", TASK))
    assert hit is not None and hit.label == "code"
    assert hit.vector_id == item["id"]


def test_writeback_is_deduplicated(tmp_path) -> None:
    layer, store, _ = _real_layer(tmp_path)

    asyncio.run(layer.writeback("新问题", "code", {"code": 0.9}, TASK))
    asyncio.run(layer.writeback("新问题", "code", {"code": 0.9}, TASK))

    assert len(store.iter_items()) == 1


def test_writeback_dedup_is_scoped_by_task(tmp_path) -> None:
    """跨 task 同文本可各存一份：测试作用域样本不再阻塞生产 task 回写。"""
    layer, store, _ = _real_layer(tmp_path)
    store.upsert_task("router_test", tenant="test", label_set=["chat", "code", "search"])

    asyncio.run(layer.writeback("新问题", "code", {"code": 0.9}, "router_test", "test"))
    asyncio.run(layer.writeback("新问题", "code", {"code": 0.9}, TASK))

    assert sorted(item["task"] for item in store.iter_items()) == [TASK, "router_test"]


def test_supersede_keeps_history_and_new_label(tmp_path) -> None:
    layer, store, _ = _real_layer(tmp_path)
    asyncio.run(layer.writeback("新问题", "code", {"code": 0.9}, TASK))
    old_id = store.iter_items()[0]["id"]

    asyncio.run(
        layer.maybe_writeback(
            "新问题",
            {"intent": "chat", "confidence": 0.5, "probabilities": {"chat": 0.5, "code": 0.48}},
            "search",
            TASK,
        )
    )

    items = store.iter_items()
    assert len(items) == 2
    old = next(item for item in items if item["id"] == old_id)
    new = next(item for item in items if item["source"] == "generative_override")
    assert old["status"] == "tombstone"
    assert new["status"] == "active" and new["protected"] is True
    assert new["label"] == "search" and new["supersedes"] == [old_id]

    store.append(
        {
            "id": "noise",
            "tenant": "default",
            "task": TASK,
            "text": "无关样本",
            "text_hash": "noise-hash",
            "label": "chat",
            "vector": [0.0, 1.0, 0.0, 0.0],
        }
    )
    asyncio.run(layer.ensure_index())
    hit = asyncio.run(layer.route("新问题", TASK))
    assert hit is not None and hit.label == "search"


def test_delete_removes_sample(tmp_path) -> None:
    layer, store, _ = _real_layer(tmp_path)
    asyncio.run(layer.writeback("新问题", "code", {"code": 0.9}, TASK))
    sample_id = store.iter_items()[0]["id"]

    store.delete([sample_id])
    asyncio.run(layer.ensure_index())

    assert store.iter_items() == []
    assert asyncio.run(layer.route("新问题", TASK)) is None


def test_writeback_failure_is_silent(tmp_path) -> None:
    layer, store, embedder = _real_layer(tmp_path)
    embedder.fail = RuntimeError("embedding down")

    asyncio.run(layer.writeback("新问题", "code", {"code": 0.9}, TASK))

    assert store.iter_items() == []
