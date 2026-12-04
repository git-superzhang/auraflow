"""参数页与样本页验收：键数一致、覆盖来源、阈值同步、批量剔除。

依赖：独立 FastAPI 子应用 + temp_db，不起真实模型。
关系：对应本次「路由配置增补」验收 1~4。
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
    return TestClient(app), store, cfg


def test_param_count_matches_properties(api) -> None:
    client, _store, cfg = api
    rows = client.get("/api/vector/params").json()
    expected = {key for key in cfg.properties if key.startswith("vector.")}
    assert {row["key"] for row in rows} == expected
    assert all(row["default"] != "" for row in rows)
    assert all(row["source"] in {"default", "global", "task"} for row in rows)


def test_global_sim_th_updates_task_table_and_source(api) -> None:
    client, _store, _cfg = api
    response = client.put(
        "/api/vector/params", json={"values": {"vector.sim_th_default": 0.9}}
    )
    assert response.status_code == 200
    row = next(r for r in response.json() if r["key"] == "vector.sim_th_default")
    assert float(row["value"]) == 0.9 and row["source"] == "global"

    task = client.get("/api/vector/tasks").json()[0]
    assert task["sim_th"] == 0.9

    reset = client.post("/api/vector/admin/reset-threshold", json={"task": TASK})
    assert reset.status_code == 200
    assert reset.json()["reset"] == [TASK]


def test_task_override_marker_and_reset(api) -> None:
    client, store, _cfg = api
    client.put(
        "/api/vector/params",
        json={"values": {"vector.gap_th_default": 0.02}, "task": TASK},
    )
    rows = client.get(f"/api/vector/params/{TASK}").json()
    row = next(r for r in rows if r["key"] == "vector.gap_th_default")
    assert row["source"] == "task" and float(row["value"]) == 0.02

    store.clear_param("vector.gap_th_default", TASK)
    rows = client.get(f"/api/vector/params/{TASK}").json()
    row = next(r for r in rows if r["key"] == "vector.gap_th_default")
    assert row["source"] == "default"


def test_samples_filter_and_batch_tombstone(api) -> None:
    client, store, _cfg = api
    layer = client.app.state.vector_layer
    asyncio.run(layer.writeback("前缀问题A", "chat", {"chat": 0.9}, TASK))
    asyncio.run(layer.writeback("前缀问题B", "chat", {"chat": 0.9}, TASK))
    asyncio.run(layer.writeback("其他问题", "chat", {"chat": 0.9}, TASK))

    page = client.get("/api/vector/samples", params={"task": TASK, "q": "前缀"}).json()
    assert page["total"] == 2

    task_row = client.get("/api/vector/tasks").json()[0]
    assert task_row["sample_count"] == 3  # 进度条按实际样本数统计

    removed = client.post(
        "/api/vector/samples/tombstone-batch", json={"task": TASK, "pattern": "前缀*"}
    ).json()
    assert removed["removed"] == 2
    assert store.is_tombstoned(
        __import__("hashlib").sha256("前缀问题A".encode("utf-8")).hexdigest()
    )
    assert len(store.iter_items()) == 3  # 墓碑保留可回溯


def test_quarantine_list_and_restore(api) -> None:
    client, store, _cfg = api
    asyncio.run(client.app.state.vector_layer.writeback("坏样本", "chat", {"chat": 0.9}, TASK))
    sample_id = store.iter_items()[0]["id"]
    store.quarantine(sample_id, "manual: 答非所问", "code")

    rows = client.get("/api/vector/quarantine", params={"task": TASK}).json()
    assert rows[0]["suggested_label"] == "code"
    restored = client.post(f"/api/vector/quarantine/{sample_id}/restore", json={"label": "code"})
    assert restored.status_code == 200 and restored.json()["label"] == "code"
