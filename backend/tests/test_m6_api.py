"""M6 验收：Documents / Knowledge / Models 路由契约。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.api.security import hash_password
from app.config import get_config
from app.main import app
from app.services.knowledge import KnowledgeHit


@pytest.fixture
def client(temp_db: None, tmp_path: Path) -> TestClient:
    cfg = get_config()
    original_hash = cfg.admin_password_hash
    original_secret = cfg.jwt_secret
    cfg.admin_password_hash = hash_password("secret")
    cfg.jwt_secret = cfg.jwt_secret or "unit-test-secret"
    with TestClient(app) as test_client:
        app.state.knowledge_service.upload_dir = tmp_path / "uploads"
        yield test_client
    cfg.admin_password_hash = original_hash
    cfg.jwt_secret = original_secret


class FakeTaskService:
    def __init__(self) -> None:
        self.created: list[Any] = []

    async def create(self, payload: Any, *, idempotency_key: str | None = None) -> tuple[dict, bool]:
        self.created.append(payload)
        return (
            {
                "task_id": "task-1",
                "status": "queued",
                "tier": payload.tier,
                "created_at": "2026-01-01T00:00:00Z",
            },
            True,
        )


def auth_headers(client: TestClient) -> dict[str, str]:
    response = client.post(
        "/api/auth/login", json={"username": "admin", "password": "secret"}
    )
    assert response.status_code == 200
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def test_upload_list_and_filter_documents(client: TestClient) -> None:
    fake_tasks = FakeTaskService()
    app.state.task_service = fake_tasks
    headers = auth_headers(client)

    upload = client.post(
        "/api/documents",
        headers=headers,
        files={"file": ("note.md", b"# Title\n\nAuraFlow knowledge test.", "text/markdown")},
        data={"tags": "架构,测试"},
    )
    assert upload.status_code == 201
    body = upload.json()
    assert body["filename"] == "note.md"
    assert body["status"] == "uploaded"
    assert fake_tasks.created[0].agent_id == "document"
    assert fake_tasks.created[0].input["kind"] == "markdown"

    listing = client.get("/api/documents", headers=headers)
    assert listing.status_code == 200
    assert listing.json()["total"] == 1
    item = listing.json()["items"][0]
    assert item["tags"] == ["架构", "测试"]
    assert item["status"] == "uploaded"

    filtered = client.get("/api/documents?tag=架构", headers=headers)
    assert filtered.json()["total"] == 1
    empty = client.get("/api/documents?tag=不存在", headers=headers)
    assert empty.json()["total"] == 0

    unsupported = client.post(
        "/api/documents",
        headers=headers,
        files={"file": ("bad.py", b"print(1)", "text/plain")},
    )
    assert unsupported.status_code == 400
    assert unsupported.json()["error"]["code"] == "validation_error"


def test_knowledge_search_endpoint_shape(client: TestClient) -> None:
    class FakeKnowledge:
        async def search(self, query: str, *, top_k: int = 3, embedding_model: str | None = None):
            assert query == "什么是 keep_alive"
            return [
                KnowledgeHit(
                    chunk_id="c1",
                    document_id="d1",
                    text="keep_alive 是模型驻留策略",
                    score=0.87,
                    position=(120, 440),
                    source="both",
                )
            ]

    app.state.knowledge_service = FakeKnowledge()
    response = client.post(
        "/api/knowledge/search",
        headers=auth_headers(client),
        json={"query": "什么是 keep_alive", "top_k": 3},
    )
    assert response.status_code == 200
    item = response.json()["items"][0]
    assert item["chunk_id"] == "c1"
    assert item["position"] == [120, 440]
    assert item["score"] == 0.87


def test_provider_registry_validation_and_guards(client: TestClient) -> None:
    headers = auth_headers(client)
    # 建 Provider
    provider = client.post(
        "/api/providers",
        headers=headers,
        json={
            "key": "p1",
            "name": "P1",
            "type": "llamacpp",
            "base_url": "http://127.0.0.1:9",
        },
    )
    assert provider.status_code == 201, provider.text
    listed = client.get("/api/providers", headers=headers)
    assert listed.status_code == 200
    assert any(item["key"] == "p1" for item in listed.json()["items"])
    bad = client.post(
        "/api/model-registry",
        headers=headers,
        json={
            "key": "bad-embed",
            "provider_key": "p1",
            "model_id": "bge-x",
            "role": "embedding",
        },
    )
    assert bad.status_code == 400, bad.text

    # chat 角色带 dim → 400
    bad_chat = client.post(
        "/api/model-registry",
        headers=headers,
        json={
            "key": "bad-chat",
            "provider_key": "p1",
            "model_id": "chat-x",
            "role": "general",
            "dim": 768,
        },
    )
    assert bad_chat.status_code == 400, bad_chat.text

    # 注册一个被默认锚点引用的模型
    model = client.post(
        "/api/model-registry",
        headers=headers,
        json={
            "key": "minicpm-think",
            "provider_key": "p1",
            "model_id": "minicpm:latest",
            "role": "fast",
        },
    )
    assert model.status_code == 201, model.text
    registry = client.get("/api/model-registry", headers=headers)
    assert registry.status_code == 200
    assert any(item["key"] == "minicpm-think" for item in registry.json()["items"])
    blocked = client.delete("/api/providers/p1", headers=headers)
    assert blocked.status_code == 409, blocked.text

    # 被锚点引用的模型 → 删除 409
    in_use = client.delete("/api/model-registry/minicpm-think", headers=headers)
    assert in_use.status_code == 409, in_use.text


def test_settings_embedding_dim_guard(client: TestClient) -> None:
    headers = auth_headers(client)
    provider = client.post(
        "/api/providers",
        headers=headers,
        json={
            "key": "p2",
            "name": "P2",
            "type": "llamacpp",
            "base_url": "http://127.0.0.1:9",
        },
    )
    assert provider.status_code == 201, provider.text
    # 先注册默认 embedding 模型（768 维），模拟真实已有索引的场景
    model_cur = client.post(
        "/api/model-registry",
        headers=headers,
        json={
            "key": "bge-base-zh",
            "provider_key": "p2",
            "model_id": "bge-base-zh:latest",
            "role": "embedding",
            "dim": 768,
        },
    )
    assert model_cur.status_code == 201, model_cur.text
    # 再注册目标 embedding 模型（1024 维）
    model_target = client.post(
        "/api/model-registry",
        headers=headers,
        json={
            "key": "bge-big",
            "provider_key": "p2",
            "model_id": "bge-big",
            "role": "embedding",
            "dim": 1024,
        },
    )
    assert model_target.status_code == 201, model_target.text

    settings = client.get("/api/settings", headers=headers).json()
    payload = settings["current"]
    payload["model"]["embedding"]["primary"] = "bge-big"
    rejected = client.put("/api/settings", headers=headers, json=payload)
    assert rejected.status_code == 400, rejected.text

    accepted = client.put(
        "/api/settings?confirm_reembed=1", headers=headers, json=payload
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["current"]["model"]["embedding"]["primary"] == "bge-big"


def test_knowledge_search_returns_409_for_incompatible_space(client: TestClient) -> None:
    from app.infra.embedding import EmbeddingCompatibilityError

    class FakeKnowledge:
        async def search(self, query: str, *, top_k: int = 3, embedding_model: str | None = None):
            raise EmbeddingCompatibilityError(
                "mixed vector spaces", details={"scope": "knowledge_query", "stored_dims": [2, 3]}
            )

    app.state.knowledge_service = FakeKnowledge()
    response = client.post(
        "/api/knowledge/search",
        headers=auth_headers(client),
        json={"query": "test", "top_k": 3},
    )
    assert response.status_code == 409
    body = response.json()["error"]
    assert body["code"] == "embedding_space_incompatible"
    assert body["details"]["action"] == "complete_reembed_first"
    assert body["details"]["stored_dims"] == [2, 3]


def test_settings_cannot_bypass_existing_vector_migration(client: TestClient) -> None:
    headers = auth_headers(client)
    provider = client.post(
        "/api/providers", headers=headers,
        json={"key": "p3", "name": "P3", "type": "llamacpp", "base_url": "http://127.0.0.1:9"},
    )
    assert provider.status_code == 201
    for key, dim in (("bge-base-zh", 2), ("bge-big", 3)):
        created = client.post(
            "/api/model-registry", headers=headers,
            json={
                "key": key, "provider_key": "p3", "model_id": key,
                "role": "embedding", "dim": dim,
            },
        )
        assert created.status_code == 201, created.text

    # RuntimeSettings 是进程级单例，先显式回到旧模型，避免受前一个 API 用例影响。
    initial = client.get("/api/settings", headers=headers).json()["current"]
    initial["model"]["embedding"]["primary"] = "bge-base-zh"
    switched = client.put("/api/settings?confirm_reembed=1", headers=headers, json=initial)
    assert switched.status_code == 200, switched.text

    async def seed() -> None:
        from app.db import repo
        from app.domain.pipeline.chunk import Chunk

        doc = await repo.create_document(
            filename="old.md", kind="markdown", content_hash=repo.new_id(), status="ready"
        )
        chunk = Chunk(
            chunk_id=repo.new_id(), source_id=0, text="old vector",
            position=(0, 10), token_count=2,
        )
        await repo.replace_document_chunks(doc.id, [chunk], [[1.0, 0.0]], "bge-base-zh")

    import asyncio
    asyncio.run(seed())
    settings = client.get("/api/settings", headers=headers).json()
    payload = settings["current"]
    payload["model"]["embedding"]["primary"] = "bge-big"
    for query in ("", "?confirm_reembed=1"):
        rejected = client.put(f"/api/settings{query}", headers=headers, json=payload)
        assert rejected.status_code == 409, rejected.text
        assert rejected.json()["error"]["details"]["action"] == "reembed_first"
        assert rejected.json()["error"]["details"]["confirm_reembed_bypasses"] is False


def test_models_endpoint_lists_registered_models(client: TestClient) -> None:
    headers = auth_headers(client)
    # 注册一个不可达 Provider 与四个角色模型；/api/models 只展示注册表内容
    created = client.post(
        "/api/providers",
        headers=headers,
        json={
            "key": "local-test",
            "name": "测试 Provider",
            "type": "llamacpp",
            "base_url": "http://127.0.0.1:9",
            "timeout_s": 1,
        },
    )
    assert created.status_code == 201, created.text
    specs = [
        ("minicpm-think", "minicpm5-2b-think:latest", "fast", None),
        ("qwen3-4b", "qwen3-4b:latest", "general", None),
        ("qwen3-think", "qwen3-4b-think:latest", "reasoning", None),
        ("bge-base-zh", "bge-base-zh:latest", "embedding", 768),
        ("bge-m3", "bge-m3:latest", "embedding", 1024),
    ]
    for key, model_id, role, dim in specs:
        response = client.post(
            "/api/model-registry",
            headers=headers,
            json={
                "key": key,
                "provider_key": "local-test",
                "model_id": model_id,
                "role": role,
                "dim": dim,
                "display_name": key,
            },
        )
        assert response.status_code == 201, response.text

    response = client.get("/api/models", headers=headers)
    assert response.status_code == 200
    body = response.json()
    assert "groups" in body
    assert "group_order" in body
    items: list[dict] = []
    for group_items in body["groups"].values():
        items.extend(group_items)
    names = {item["name"] for item in items}
    assert {
        "qwen3-4b:latest",
        "minicpm5-2b-think:latest",
        "bge-m3:latest",
        "bge-base-zh:latest",
    } <= names
    groups = {item["group"] for item in items}
    assert {"fast", "general", "reasoning", "embedding"} <= groups
    assert all(item["status"] in ("registered", "ok", "down") for item in items)
    assert all(item["registered"] for item in items)


def test_document_agent_registered(client: TestClient) -> None:
    detail = client.get("/api/agents/document", headers=auth_headers(client))
    assert detail.status_code == 200
    body = detail.json()
    assert body["execution_mode"] == "async"
    assert body["input_schema"]["title"] == "DocumentInput"


def test_runtime_settings_get_update_reset(client: TestClient) -> None:
    headers = auth_headers(client)

    # 初始：current 与 defaults 结构完整
    got = client.get("/api/settings", headers=headers)
    assert got.status_code == 200
    body = got.json()
    assert "model" in body["current"] and "search" in body["current"]
    assert "router" in body["current"]
    assert body["defaults"]["model"]["num_ctx"] >= 512

    # 更新：修改温度后立即生效并持久化
    payload = body["current"]
    payload["model"]["temperature"] = 1.23
    payload["search"]["retrieval_top_k"] = 4
    payload["router"]["fallback_threshold"] = 0.7
    put = client.put("/api/settings", headers=headers, json=payload)
    assert put.status_code == 200
    assert put.json()["current"]["model"]["temperature"] == 1.23
    assert put.json()["current"]["search"]["retrieval_top_k"] == 4
    assert put.json()["current"]["router"]["fallback_threshold"] == 0.7

    # 重新读取仍是新值
    again = client.get("/api/settings", headers=headers).json()
    assert again["current"]["model"]["temperature"] == 1.23

    # 恢复默认
    reset = client.post("/api/settings/reset", headers=headers)
    assert reset.status_code == 200
    assert reset.json()["current"] == reset.json()["defaults"]


def test_router_route_api(client: TestClient) -> None:
    """对外路由接口返回兜底来源，并校验鉴权。"""
    from app.schemas.router import IntentLabel, RouteResult

    headers = auth_headers(client)

    class FakeRouterService:
        async def route(self, state: str, *, task: str | None = None) -> RouteResult:
            assert state == "今天上海天气"
            return RouteResult(
                intent=IntentLabel.SEARCH,
                confidence=0.2,
                probabilities={"search": 0.2, "chat": 0.1},
                fallback=False,
                source="generative",
                model="qwen3-4b",
                low_confidence=True,
                elapsed_ms=12,
            )

    client.app.state.router_service = FakeRouterService()  # type: ignore[attr-defined]

    ok = client.post("/api/router/route", headers=headers, json={"state": "今天上海天气"})
    assert ok.status_code == 200
    body = ok.json()
    assert body["intent"] == "search"
    assert body["source"] == "generative"
    assert body["low_confidence"] is True

    unauth = client.post("/api/router/route", json={"state": "今天上海天气"})
    assert unauth.status_code == 401
