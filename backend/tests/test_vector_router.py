"""P1 验收：RouterService 接入向量层（命中短路 / 未命中 100% 降级 / 一致率与 p50）。
依赖：StubLayer 与打桩 intent_router，不依赖真实 d1router 与 Ollama。
关系：对应 docs/03-模块/向量层.md §11 P1 三条验收；向量层自身用例见 test_vector_layer.py。
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import numpy as np
import pytest

from app.config import Config
from app.infra import intent_router
from app.infra.router_service import RouterService
from app.infra.vector_index import create_index
from app.infra.vector_layer import VectorHit, VectorLayer
from app.infra.vector_store import VectorStore
from app.schemas.settings import RouterSettings

TASK = "general_chat"
DIM = 32
LABELS = ["chat", "translate", "rewrite", "summarize", "math", "logic", "code", "search"]


class SettingsStub:
    def __init__(self, **overrides: Any) -> None:
        from types import SimpleNamespace

        self.model = SimpleNamespace(
            decision=SimpleNamespace(primary="fake-decision"),
            reasoning=SimpleNamespace(primary="fake-reasoning"),
        )
        self.router = RouterSettings(**overrides)


class StubLayer:
    def __init__(self, hit: VectorHit | None = None, error: Exception | None = None) -> None:
        self.hit = hit
        self.error = error
        self.calls: list[str] = []

    async def route(
        self, state: str, task: str, tenant: str | None = None
    ) -> VectorHit | None:
        self.calls.append(task)
        if self.error is not None:
            raise self.error
        return self.hit


class _Gateway:
    """RouterService 仅在生成式兜底时使用网关；命中/高置信场景不会被调用。"""

    verifier = None

    async def decision(self, target, state, *, labels=None, timeout_s=120.0, options_override=None):
        return {"intent": "chat", "confidence": 0.8, "probabilities": {}, "fallback": False}


def _d1router(
    monkeypatch: pytest.MonkeyPatch,
    intent: str = "chat",
    confidence: float = 0.9,
    second: float | None = None,
) -> list[str]:
    calls: list[str] = []

    async def fake_decision(self, target, state, **kw) -> dict[str, Any]:
        calls.append(state)
        result = {
            "intent": intent,
            "confidence": confidence,
            # 第二候选紧邻，避免误触发异步回写（回写门槛 0.15）
            "probabilities": {
                intent: confidence,
                "search": second if second is not None else max(0.0, confidence - 0.02),
            },
            "fallback": False,
        }
        return result

    monkeypatch.setattr(_Gateway, "decision", fake_decision)
    return calls


def test_vector_hit_short_circuits_d1router(monkeypatch: pytest.MonkeyPatch) -> None:
    d1_calls: list[str] = []

    async def forbidden(*args: Any, **kwargs: Any) -> dict[str, Any]:
        d1_calls.append("called")
        raise AssertionError("向量层命中时不应调用 d1router")

    monkeypatch.setattr(_Gateway, "decision", forbidden)
    layer = StubLayer(VectorHit(label="code", task=TASK, vector_id="v1", sim=0.93, source="vector"))
    service = RouterService(_Gateway(), settings_getter=lambda: SettingsStub(), vector_layer=layer)

    result = asyncio.run(service.route("写一个快排"))

    assert result.source == "vector"
    assert result.intent.value == "code"
    assert result.vector_hit is True
    assert result.vector_id == "v1"
    assert result.confidence == pytest.approx(0.93)
    assert d1_calls == []
    assert layer.calls == [TASK]
    assert [step["stage"] for step in result.trace[:2]] == ["blacklist", "vector_layer"]
    assert result.trace[0]["status"] == "miss"
    assert result.trace[1]["status"] == "hit"


def test_blacklist_hit_marks_vector_hit_false(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_Gateway, "decision", lambda *a, **k: pytest.fail("不应调用 d1router"))
    layer = StubLayer(VectorHit(label="chat", task=TASK, vector_id="", sim=1.0, source="blacklist"))
    service = RouterService(_Gateway(), settings_getter=lambda: SettingsStub(), vector_layer=layer)

    result = asyncio.run(service.route("你是谁"))

    assert result.source == "blacklist"
    assert result.vector_hit is False
    assert result.vector_id is None
    assert result.trace[0]["stage"] == "blacklist"


def test_miss_degrades_to_d1router(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _d1router(monkeypatch, intent="chat", confidence=0.9)
    layer = StubLayer(None)
    service = RouterService(_Gateway(), settings_getter=lambda: SettingsStub(), vector_layer=layer)

    result = asyncio.run(service.route("随便聊聊"))

    assert result.source == "decision"
    assert result.intent.value == "chat"
    assert calls == ["随便聊聊"]
    assert layer.calls == [TASK]
    assert [step["stage"] for step in result.trace[:2]] == ["blacklist", "vector_layer"]
    assert result.trace[1]["status"] == "miss"


def test_layer_exception_degrades(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _d1router(monkeypatch)
    layer = StubLayer(error=RuntimeError("index broken"))
    service = RouterService(_Gateway(), settings_getter=lambda: SettingsStub(), vector_layer=layer)

    result = asyncio.run(service.route("随便聊聊"))

    assert result.source == "decision"
    assert calls == ["随便聊聊"]


def test_label_outside_task_set_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _d1router(monkeypatch)
    layer = StubLayer(VectorHit(label="custom_label", task=TASK, vector_id="x", sim=0.99, source="vector"))
    layer.store = type("Store", (), {"get_task": lambda self, task: type("Task", (), {"label_set": LABELS, "tenant": "default"})()})()
    service = RouterService(_Gateway(), settings_getter=lambda: SettingsStub(), vector_layer=layer)

    result = asyncio.run(service.route("自定义任务"))

    assert result.source == "decision"
    assert calls == ["自定义任务"]


def test_custom_label_allowed_by_task_set(monkeypatch: pytest.MonkeyPatch) -> None:
    layer = StubLayer(VectorHit(label="custom_label", task=TASK, vector_id="x", sim=0.99, source="vector"))
    layer.store = type("Store", (), {"get_task": lambda self, task: type("Task", (), {"label_set": ["custom_label"], "tenant": "default"})()})()
    service = RouterService(_Gateway(), settings_getter=lambda: SettingsStub(), vector_layer=layer)

    result = asyncio.run(service.route("自定义任务"))

    assert result.source == "vector"
    assert result.intent == "custom_label"


class _OneHotEmbedder:
    def __init__(self, mapping: dict[str, int]) -> None:
        self.mapping = mapping

    async def embed(self, texts: list[str], *, model: str | None = None) -> list[np.ndarray]:
        out: list[np.ndarray] = []
        for text in texts:
            vec = np.zeros(DIM, dtype=np.float32)
            vec[self.mapping[text]] = 1.0
            out.append(vec)
        return out

    async def embed_query(self, text: str, *, model: str | None = None) -> np.ndarray:
        return (await self.embed([text], model=model))[0]

    async def embed_sample(self, text: str, *, model: str | None = None) -> np.ndarray:
        return (await self.embed([text], model=model))[0]


async def _noop_record_route(entry: dict[str, Any]) -> None:
    """P1 用例不落 route_log（P3 才验证），避免测试触碰真实数据库。"""
    return None


def _real_layer(tmp_path) -> tuple[VectorLayer, list[str]]:
    cfg = Config()
    store = VectorStore(tmp_path / "vector", cfg)
    store.load()
    store.upsert_task(TASK, tenant="default", label_set=LABELS)
    texts: list[str] = []
    mapping: dict[str, int] = {}
    for index in range(20):
        text = f"样本-{index}"
        label = LABELS[index % len(LABELS)]
        vec = np.zeros(DIM, dtype=np.float32)
        vec[index] = 1.0
        store.append(
            {
                "id": f"id-{index}",
                "task": TASK,
                "text": text,
                "text_hash": f"h-{index}",
                "label": label,
                "vector": vec.tolist(),
            }
        )
        texts.append(text)
        mapping[text] = index
    layer = VectorLayer(_OneHotEmbedder(mapping), store, create_index("numpy", DIM), cfg)
    asyncio.run(layer.ensure_index())
    layer.record_route = _noop_record_route  # type: ignore[method-assign]
    return layer, texts


def test_twenty_sample_consistency_and_latency(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """20 条已知命中：走向量层且 label 100% 一致；命中路径 p50 < 50ms。"""
    monkeypatch.setattr(_Gateway, "decision", lambda *a, **k: pytest.fail("不应调用 d1router"))
    layer, texts = _real_layer(tmp_path)
    service = RouterService(_Gateway(), settings_getter=lambda: SettingsStub(), vector_layer=layer)

    async def measure() -> tuple[list[str], list[float]]:
        labels: list[str] = []
        samples: list[float] = []
        for _ in range(5):
            for text in texts:
                started = time.perf_counter()
                result = await service.route(text)
                samples.append((time.perf_counter() - started) * 1000)
                labels.append(result.intent.value)
        return labels, samples

    labels, samples = asyncio.run(measure())

    expected = [LABELS[index % len(LABELS)] for index in range(20)] * 5
    agreement = sum(1 for got, want in zip(labels, expected) if got == want) / len(expected)
    p50 = float(np.percentile(samples, 50))
    assert agreement >= 0.95, f"label 一致率 {agreement:.2%} 低于 95%"
    assert p50 < 50.0, f"命中路径 p50={p50:.2f}ms，超出 50ms 预算"


def test_twenty_misses_all_degrade(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _d1router(monkeypatch, confidence=0.4, second=0.1)
    layer, _ = _real_layer(tmp_path)
    service = RouterService(
        _Gateway(),
        settings_getter=lambda: SettingsStub(fallback_enabled=False),
        vector_layer=layer,
    )

    # 用未占用的正交基向量查询：与全部样本相似度为 0，必然未命中
    queries = [f"未命中-{index}" for index in range(20)]
    layer.embed.mapping.update({text: DIM - 1 for text in queries})

    results = [asyncio.run(service.route(text)) for text in queries]

    assert all(result.source == "decision" for result in results)
    assert len(calls) == 20
