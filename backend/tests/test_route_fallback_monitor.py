"""路由决策 fallback 与安全默认 chat 的独立监控契约。"""

from __future__ import annotations

import asyncio

import numpy as np
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.deps import require_user
from app.api.routes import vector_admin
from app.config import Config
from app.infra.vector_index import create_index
from app.infra.vector_layer import VectorLayer
from app.infra.vector_store import VectorStore


class _FixedEmbedder:
    async def embed(self, texts: list[str], *, model: str | None = None):
        return [np.asarray([1.0, 0.0], dtype=np.float32) for _ in texts]

    async def embed_query(self, text: str, *, model: str | None = None):
        return (await self.embed([text], model=model))[0]

    async def embed_sample(self, text: str, *, model: str | None = None):
        return (await self.embed([text], model=model))[0]


def test_concurrent_vector_route_stats_are_context_isolated(tmp_path):
    cfg = Config()
    store = VectorStore(tmp_path / "vector", cfg)
    layer = VectorLayer(_FixedEmbedder(), store, create_index("numpy", 2), cfg)

    async def scenario():
        async def route_stats(name: str, delay: float):
            await asyncio.sleep(delay)
            layer._last_stats = {"task": name, "candidate_count": 1}
            # 模拟一次路由后的异步交错：另一个请求可能在此期间写入全局快照。
            await asyncio.sleep(0.02)
            return layer.last_stats()

        return await asyncio.gather(
            route_stats("slow", 0),
            route_stats("fast", 0.005),
        )

    slow, fast = asyncio.run(scenario())
    assert slow["task"] == "slow"
    assert fast["task"] == "fast"

    async def empty_route_stats():
        layer._last_stats = {}
        return layer.last_stats()

    assert asyncio.run(empty_route_stats()) == {}


def test_route_stats_separates_safe_default_chat_fallback(tmp_path, temp_db):
    cfg = Config()
    store = VectorStore(tmp_path / "vector", cfg)
    store.load()
    store.upsert_task("general_chat", tenant="default", label_set=["chat", "search"])
    layer = VectorLayer(_FixedEmbedder(), store, create_index("numpy", 2), cfg)
    asyncio.run(layer.ensure_index())

    async def seed():
        await store.record_route({
            "task": "general_chat", "intent": "chat", "source": "decision",
            "decision_fallback": True, "default_chat_fallback": True, "elapsed_ms": 10,
        })
        await store.record_route({
            "task": "general_chat", "intent": "search", "source": "generative",
            "decision_fallback": False, "default_chat_fallback": False, "elapsed_ms": 20,
        })

    asyncio.run(seed())
    app = FastAPI()
    app.include_router(vector_admin.router)
    app.state.vector_layer = layer
    app.dependency_overrides[require_user] = lambda: {"username": "test-admin"}
    client = TestClient(app)

    response = client.get("/api/vector/stats")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["decision_fallback_total"] == 1
    assert body["default_chat_fallback_total"] == 1
    assert body["default_chat_fallback_rate"] == 0.5

    logs = client.get("/api/vector/logs")
    assert logs.status_code == 200, logs.text
    by_intent = {item["intent"]: item for item in logs.json()["items"]}
    assert by_intent["chat"]["default_chat_fallback"] is True
    assert by_intent["search"]["default_chat_fallback"] is False
