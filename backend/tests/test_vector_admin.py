"""P5 验收：/api/vector/* 五个 tab 的后端 CRUD（tasks/logs/samples/blacklist/health）。
依赖：独立 FastAPI 子应用 + temp_db；不启动完整主应用与真实模型。
关系：对应 docs/03-模块/向量层.md §9 与 §11 P5。
"""

from __future__ import annotations

import asyncio

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes import vector_admin
from app.config import Config
from app.infra.vector_index import create_index
from app.infra.vector_layer import VectorLayer
from app.infra.vector_store import VectorStore

TASK = "general_chat"


class _FixedEmbedder:
    async def embed(self, texts: list[str], *, model: str | None = None) -> list[np.ndarray]:
        return [np.asarray([1.0, 0.0], dtype=np.float32) for _ in texts]

    async def embed_query(self, text: str, *, model: str | None = None) -> np.ndarray:
        return (await self.embed([text], model=model))[0]

    async def embed_sample(self, text: str, *, model: str | None = None) -> np.ndarray:
        return (await self.embed([text], model=model))[0]


@pytest.fixture
def api(tmp_path, temp_db):
    cfg = Config()
    store = VectorStore(tmp_path / "vector", cfg)
    store.load()
    store.upsert_task(TASK, tenant="default", label_set=["chat", "code"])
    layer = VectorLayer(_FixedEmbedder(), store, create_index("numpy", 2), cfg)
    asyncio.run(layer.ensure_index())

    app = FastAPI()
    app.include_router(vector_admin.router)
    app.state.vector_layer = layer
    # /api/vector/* 与其余 /api/* 一致需 JWT；单测以桩替身跳过鉴权链路
    from app.api.deps import require_user

    app.dependency_overrides[require_user] = lambda: {"username": "test-admin"}
    return TestClient(app), store, layer


def test_builtin_test_task_seeded_and_preserved(tmp_path) -> None:
    from app.main import _ensure_test_task

    cfg = Config()
    store = VectorStore(tmp_path / "vector", cfg)
    store.load()

    _ensure_test_task(store, cfg)
    seeded = store.get_task("router_test")
    assert seeded is not None
    assert seeded.tenant == "test"
    assert len(seeded.label_set) == 8
    assert seeded.label_descriptions["code"]

    store.upsert_task(
        "router_test",
        tenant="test",
        label_set=["chat"],
        label_descriptions={"chat": "人工配置"},
    )
    _ensure_test_task(store, cfg)  # 已存在时不覆盖
    assert store.get_task("router_test").label_set == ["chat"]


def test_tasks_upsert_and_toggle(api) -> None:
    client, _, _ = api

    listed = client.get("/api/vector/tasks")
    assert listed.status_code == 200
    assert [item["task"] for item in listed.json()] == [TASK]

    created = client.post(
        "/api/vector/tasks",
        json={
            "task": "doc_qa",
            "tenant": "t2",
            "label_set": ["chat"],
            "label_descriptions": {"chat": "闲聊"},
        },
    )
    assert created.status_code == 200 and created.json()["tenant"] == "t2"
    assert created.json()["label_descriptions"] == {"chat": "闲聊"}

    toggled = client.patch("/api/vector/tasks/doc_qa", json={"enabled": False})
    assert toggled.status_code == 200 and toggled.json()["enabled"] is False


def test_blacklist_crud(api) -> None:
    client, _, _ = api
    entry = {"tenant": "default", "task": TASK, "normalized": " 你是谁 ", "label": "chat"}

    assert client.put("/api/vector/blacklist", json=entry).status_code == 200
    rows = client.get("/api/vector/blacklist").json()
    assert rows[0]["normalized"] == "你是谁"  # 服务端统一归一化

    removed = client.delete(
        "/api/vector/blacklist", params={"tenant": "default", "task": TASK, "normalized": "你是谁"}
    )
    assert removed.status_code == 200
    assert client.get("/api/vector/blacklist").json() == []


def test_sample_report_restore_and_tombstone(api) -> None:
    client, store, layer = api
    asyncio.run(layer.writeback("新问题", "chat", {"chat": 0.9}, TASK))

    page = client.get("/api/vector/samples", params={"task": TASK}).json()
    assert page["total"] == 1 and page["items"][0]["status"] == "active"
    sample_id = page["items"][0]["id"]

    reported = client.post(
        f"/api/vector/samples/{sample_id}/quarantine", json={"reason": "答非所问"}
    )
    assert reported.status_code == 200
    assert reported.json()["status"] == "quarantined"
    assert reported.json()["quarantine_reason"] == "manual: 答非所问"

    restored = client.post(f"/api/vector/samples/{sample_id}/restore")
    assert restored.status_code == 200 and restored.json()["status"] == "active"

    deleted = client.delete(f"/api/vector/samples/{sample_id}")
    assert deleted.status_code == 200 and deleted.json()["deleted"] is True
    # 默认列表排除墓碑，显式按状态筛选才能查到
    assert client.get("/api/vector/samples").json()["total"] == 0
    tombstones = client.get("/api/vector/samples", params={"status": "tombstone"}).json()
    assert tombstones["total"] == 1 and tombstones["items"][0]["status"] == "tombstone"
    assert store.is_tombstoned(store.iter_items()[0]["text_hash"]) is True


def test_manual_override_is_protected(api) -> None:
    client, _, _ = api

    created = client.post(
        "/api/vector/overrides",
        json={"task": TASK, "tenant": "default", "text": "固定问法", "label": "code"},
    )

    assert created.status_code == 200
    body = created.json()
    assert body["protected"] is True and body["source"] == "override"


def test_metrics_and_manual_feedback(api) -> None:
    client, store, _ = api

    async def seed() -> None:
        await store.record_route(
            {"task": TASK, "stage": "vector", "hit": True, "elapsed_ms": 10, "source": "vector"}
        )
        await store.record_route(
            {
                "task": TASK,
                "stage": "d1router",
                "hit": False,
                "elapsed_ms": 40,
                "source": "d1router",
                "vector_error": "TimeoutError",
            }
        )

    asyncio.run(seed())

    metrics = client.get("/api/vector/metrics", params={"range": "24h", "task": TASK})
    assert metrics.status_code == 200
    body = metrics.json()
    assert body["bucket"] == "1h"
    assert body["overview"]["total"] == 2
    assert body["overview"]["hit_rate"] == pytest.approx(0.5)
    assert body["overview"]["errors"] == 1
    assert sum(bucket["total"] for bucket in body["buckets"]) == 2

    rows = client.get("/api/vector/logs", params={"task": TASK}).json()["items"]
    hit_row = next(row for row in rows if row["stage"] == "vector")
    marked = client.post(
        f"/api/vector/logs/{hit_row['id']}/feedback",
        json={"feedback": "misrouted", "correct_label": "code"},
    )
    assert marked.status_code == 200
    assert marked.json()["feedback"] == "misrouted"
    assert marked.json()["correct_label"] == "code"

    updated = client.get("/api/vector/metrics", params={"range": "24h", "task": TASK}).json()
    assert updated["overview"]["misroute_rate"] == pytest.approx(0.5)

    revoked = client.post(
        f"/api/vector/logs/{hit_row['id']}/feedback", json={"feedback": "none"}
    )
    assert revoked.status_code == 200
    assert revoked.json()["feedback"] is None


class _RouteResultStub:
    def model_dump(self, mode: str = "json") -> dict:
        return {"intent": "chat", "source": "d1router"}


class _RouterStub:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    async def route(self, state: str, **kwargs) -> _RouteResultStub:
        self.calls.append((state, kwargs))
        return _RouteResultStub()


def test_online_test_passes_selected_tenant_and_task(api) -> None:
    client, _, _ = api
    stub = _RouterStub()
    client.app.state.router_service = stub

    response = client.post(
        "/api/vector/test",
        json={"tenant": "default", "task": TASK, "state": "你好"},
    )

    assert response.status_code == 200
    state, kwargs = stub.calls[0]
    assert state == "你好"
    assert kwargs["tenant"] == "default"
    assert kwargs["task"] == TASK
    assert kwargs["allow_writeback"] is False

    missing = client.post(
        "/api/vector/test",
        json={"tenant": "default", "task": "missing", "state": "你好"},
    )
    assert missing.status_code == 404


def test_logs_export_and_health(api) -> None:
    client, store, _ = api
    asyncio.run(
        store.record_route(
            {
                "task": TASK,
                "text_hash": "h1",
                "stage": "vector",
                "intent": "code",
                "confidence": 0.9,
                "hit": True,
                "elapsed_ms": 12,
                "source": "vector",
            }
        )
    )

    logs = client.get("/api/vector/logs", params={"task": TASK}).json()
    assert logs["total"] == 1 and logs["items"][0]["stage"] == "vector"

    exported = client.get("/api/vector/logs/export", params={"task": TASK})
    assert exported.status_code == 200
    assert "text_hash" in exported.text

    health = client.get("/api/vector/health").json()
    assert health["sample_requests"] == 1
    assert health["hit_rate"] == pytest.approx(1.0)

    rebuilt = client.post("/api/vector/reindex")
    assert rebuilt.status_code == 200 and rebuilt.json()["backend"] == "NumpyIndex"
