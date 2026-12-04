"""P3 验收：route_log SQLite 落盘 + RouterService 日志字段。
依赖：temp_db 夹具（建表）与 LoggingLayer 桩；不依赖真实 d1router。
关系：对应 docs/03-模块/向量层.md §3.6 与 §11 P3。
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.config import Config
from app.infra import intent_router
from app.infra.router_service import RouterService
from app.infra.vector_layer import VectorHit
from app.infra.vector_store import VectorStore
from app.schemas.settings import RouterSettings

TASK = "general_chat"


class SettingsStub:
    """极简桩：只提供 RouterSettings + 决策/兜底锚点 primary。"""

    def __init__(self, **overrides):
        from types import SimpleNamespace

        self.model = SimpleNamespace(
            decision=SimpleNamespace(primary="fake-decision"),
            reasoning=SimpleNamespace(primary="fake-reasoning"),
        )
        self.router = RouterSettings(**overrides)


class _Gateway:
    async def decision(self, target, state, *, labels=None, timeout_s=120.0, options_override=None):
        return {"intent": "chat", "confidence": 0.8, "probabilities": {}, "fallback": False}


class LoggingLayer:
    """只记录 RouterService 传入的日志条目，验证字段与阶段。"""

    def __init__(self, hit: VectorHit | None = None) -> None:
        self.hit = hit
        self.entries: list[dict[str, Any]] = []

    async def route(
        self, state: str, task: str, tenant: str | None = None
    ) -> VectorHit | None:
        return self.hit

    async def record_route(self, entry: dict[str, Any]) -> None:
        self.entries.append(entry)


def test_route_log_persists_and_queries(tmp_path, temp_db) -> None:
    cfg = Config()
    store = VectorStore(tmp_path / "vector", cfg)
    store.load()
    store.upsert_task(TASK, tenant="t1", label_set=["chat"])

    async def flow() -> tuple[list[dict[str, Any]], int]:
        await store.record_route(
            {
                "task": TASK,
                "text_hash": "h1",
                "stage": "vector",
                "intent": "code",
                "confidence": 0.93,
                "top_sim": 0.95,
                "gap": 0.2,
                "sim_th": 0.82,
                "gap_th": 0.06,
                "d1router_gap": 0.0,
                "hit": True,
                "writeback": False,
                "writeback_reason": "gap_low",
                "candidate_count": 10,
                "elapsed_ms": 12,
                "source": "vector",
            }
        )
        return await store.query_routes(task=TASK)

    rows, total = asyncio.run(flow())

    assert total == 1
    row = rows[0]
    assert row["tenant"] == "t1"  # 未显式传 tenant 时按 registry 回填
    assert row["stage"] == "vector"
    assert row["intent"] == "code"
    assert row["hit"] is True
    assert row["top_sim"] == pytest.approx(0.95)
    assert row["writeback_reason"] == "gap_low"
    assert row["candidate_count"] == 10


def test_query_routes_filters_by_tenant(tmp_path, temp_db) -> None:
    cfg = Config()
    store = VectorStore(tmp_path / "vector", cfg)
    store.load()

    async def flow() -> tuple[list[dict[str, Any]], int]:
        for tenant, task in (("t1", "general_chat"), ("t2", "general_chat")):
            await store.record_route(
                {"tenant": tenant, "task": task, "stage": "decision", "hit": False}
            )
        rows, total = await store.query_routes(tenant="t2")
        return rows, total

    rows, total = asyncio.run(flow())
    assert total == 1 and rows[0]["tenant"] == "t2"


def _install_d1(monkeypatch: pytest.MonkeyPatch, probabilities: dict[str, float]) -> None:
    async def fake_decision(self, target, state, **kw) -> dict[str, Any]:
        return {
            "intent": "chat",
            "confidence": 0.9,
            "probabilities": probabilities,
            "fallback": False,
        }

    monkeypatch.setattr(_Gateway, "decision", fake_decision)


def test_router_logs_d1router_stage(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_d1(monkeypatch, {"chat": 0.9, "search": 0.85})
    layer = LoggingLayer()
    service = RouterService(_Gateway(), settings_getter=lambda: SettingsStub(), vector_layer=layer)

    async def run() -> None:
        await service.route("随便聊聊")
        await asyncio.sleep(0.01)

    asyncio.run(run())

    assert len(layer.entries) == 1
    entry = layer.entries[0]
    assert entry["stage"] == "decision"
    assert entry["source"] == "decision"
    assert entry["d1router_gap"] == pytest.approx(0.05)
    assert entry["writeback"] is False


def test_router_logs_vector_hit_details() -> None:
    hit = VectorHit(
        label="code",
        task=TASK,
        vector_id="v1",
        sim=0.93,
        source="vector",
        gap=0.4,
        sim_th=0.82,
        gap_th=0.06,
    )
    layer = LoggingLayer(hit)
    service = RouterService(_Gateway(), settings_getter=lambda: SettingsStub(), vector_layer=layer)

    async def run() -> None:
        await service.route("写个快排")
        await asyncio.sleep(0.01)

    asyncio.run(run())

    entry = layer.entries[0]
    assert entry["stage"] == "vector"
    assert entry["hit"] is True
    assert entry["top_sim"] == pytest.approx(0.93)
    assert entry["sim_th"] == pytest.approx(0.82)
    assert entry["gap"] == pytest.approx(0.4)


def test_route_uses_requested_task_namespace(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_d1(monkeypatch, {"chat": 0.9, "search": 0.85})
    layer = LoggingLayer()
    service = RouterService(_Gateway(), settings_getter=lambda: SettingsStub(), vector_layer=layer)

    async def run() -> None:
        await service.route("你好", task="router_test")
        await asyncio.sleep(0.01)

    asyncio.run(run())

    assert layer.entries[0]["task"] == "router_test"
