"""M5 验收：认证 / Agent / Task 路由契约。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.api.security import hash_password
from app.config import get_config
from app.main import app


@pytest.fixture
def client(temp_db: None) -> TestClient:
    cfg = get_config()
    original_hash = cfg.admin_password_hash
    original_secret = cfg.jwt_secret
    cfg.admin_password_hash = hash_password("secret")
    cfg.jwt_secret = cfg.jwt_secret or "unit-test-secret"
    with TestClient(app) as test_client:
        yield test_client
    cfg.admin_password_hash = original_hash
    cfg.jwt_secret = original_secret


def auth_headers(client: TestClient) -> dict[str, str]:
    response = client.post(
        "/api/auth/login", json={"username": "admin", "password": "secret"}
    )
    assert response.status_code == 200
    token = response.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def test_login_error_and_success(client: TestClient) -> None:
    bad = client.post("/api/auth/login", json={"username": "admin", "password": "wrong"})
    assert bad.status_code == 401
    body = bad.json()
    assert body["error"]["code"] == "invalid_credentials"
    assert body["error"]["request_id"]
    assert bad.headers["X-Request-Id"]
    assert bad.headers["X-Api-Version"] == "1"

    ok = client.post("/api/auth/login", json={"username": "admin", "password": "secret"})
    assert ok.status_code == 200
    payload = ok.json()
    assert payload["token_type"] == "bearer"
    assert payload["expires_in"] == 7200
    assert payload["access_token"] and payload["refresh_token"]

    refreshed = client.post(
        "/api/auth/refresh", json={"refresh_token": payload["refresh_token"]}
    )
    assert refreshed.status_code == 200
    assert refreshed.json()["access_token"]


def test_agents_requires_auth_and_lists_general_chat(client: TestClient) -> None:
    unauthorized = client.get("/api/agents")
    assert unauthorized.status_code == 401
    assert unauthorized.json()["error"]["code"] == "unauthorized"

    headers = auth_headers(client)
    listing = client.get("/api/agents", headers=headers)
    assert listing.status_code == 200
    names = sorted(item["name"] for item in listing.json()["items"])
    # P7 新增 5 个批处理 Agent，原有 document / general_chat 仍在
    assert "document" in names
    assert "general_chat" in names
    assert len(names) >= 7  # 2 原有 + 5 批处理

    detail = client.get("/api/agents/general_chat", headers=headers)
    assert detail.status_code == 200
    body = detail.json()
    assert body["execution_mode"] == "both"
    assert body["default_model_profile"] == "minicpm-think"
    assert body["input_schema"]["title"] == "ChatInput"
    assert "content" in body["input_schema"]["properties"]

    missing = client.get("/api/agents/nope", headers=headers)
    assert missing.status_code == 404


def test_tasks_idempotency_query_cancel(client: TestClient) -> None:
    headers = {**auth_headers(client), "Idempotency-Key": "task-key-1"}
    body = {
        "agent_id": "general_chat",
        "input": {"content": "后台任务"},
        "tier": "scheduled",
        "scheduled_at": "2099-01-01T00:00:00Z",
        "timeout_s": 60,
    }
    first = client.post("/api/tasks", json=body, headers=headers)
    assert first.status_code == 201
    task_id = first.json()["task_id"]
    # P1：未到 scheduled_at 的任务保持 scheduled，不提前进入队列
    assert first.json()["status"] == "scheduled"

    duplicate = client.post("/api/tasks", json=body, headers=headers)
    assert duplicate.status_code == 200
    assert duplicate.json()["task_id"] == task_id

    conflict = client.post(
        "/api/tasks",
        json={**body, "input": {"content": "不同入参"}},
        headers=headers,
    )
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "idempotency_conflict"

    detail = client.get(f"/api/tasks/{task_id}", headers=auth_headers(client))
    assert detail.status_code == 200
    detail_body = detail.json()
    assert detail_body["status"] == "scheduled"
    assert detail_body["scheduled_at"] == "2099-01-01T00:00:00Z"
    assert detail_body["available_at"] == "2099-01-01T00:00:00Z"
    assert detail_body["resumable"] is False
    assert detail_body["progress"] is None
    assert detail_body["agent_id"] == "general_chat"
    assert detail_body["runs"] == []

    listing = client.get("/api/tasks", headers=auth_headers(client))
    assert listing.status_code == 200
    assert listing.json()["total"] == 1

    cancelled = client.post(f"/api/tasks/{task_id}/cancel", headers=auth_headers(client))
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"

    again = client.post(f"/api/tasks/{task_id}/cancel", headers=auth_headers(client))
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "task_not_cancellable"


def test_delete_task_requires_terminal_and_cleans_up(client: TestClient) -> None:
    headers = {**auth_headers(client), "Idempotency-Key": "task-key-delete"}
    body = {
        "agent_id": "general_chat",
        "input": {"content": "待删除任务"},
        "tier": "scheduled",
        "scheduled_at": "2099-01-01T00:00:00Z",
        "timeout_s": 60,
    }
    created = client.post("/api/tasks", json=body, headers=headers)
    assert created.status_code == 201
    task_id = created.json()["task_id"]

    # 排队中任务不允许直接删除
    blocked = client.delete(f"/api/tasks/{task_id}", headers=headers)
    assert blocked.status_code == 409
    assert blocked.json()["error"]["code"] == "task_not_deletable"

    assert client.post(f"/api/tasks/{task_id}/cancel", headers=headers).status_code == 200
    deleted = client.delete(f"/api/tasks/{task_id}", headers=headers)
    assert deleted.status_code == 200
    assert deleted.json()["deleted"] is True
    assert deleted.json()["task_id"] == task_id

    assert client.get(f"/api/tasks/{task_id}", headers=headers).status_code == 404
    assert client.get("/api/tasks", headers=headers).json()["total"] == 0
    assert client.delete(f"/api/tasks/{task_id}", headers=headers).status_code == 404


def test_task_scheduled_requires_time(client: TestClient) -> None:
    response = client.post(
        "/api/tasks",
        json={"agent_id": "general_chat", "input": {}, "tier": "scheduled"},
        headers=auth_headers(client),
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "validation_error"

# ---- P1 闭环回归 ----


def test_schedule_crud_and_run_now(client: TestClient) -> None:
    headers = auth_headers(client)
    created = client.post(
        "/api/schedules",
        json={
            "agent_id": "general_chat",
            "cron": "0 3 * * *",
            "timezone": "Asia/Shanghai",
            "overlap_policy": "skip",
            "input": {"content": "定时任务"},
        },
        headers=headers,
    )
    assert created.status_code == 201, created.text
    schedule = created.json()
    assert schedule["enabled"] is True
    assert schedule["next_run_at"]
    schedule_id = schedule["id"]

    listed = client.get("/api/schedules", headers=headers)
    assert listed.status_code == 200
    assert listed.json()["items"][0]["id"] == schedule_id

    run_now = client.post(f"/api/schedules/{schedule_id}/run-now", headers=headers)
    assert run_now.status_code == 200, run_now.text
    task_id = run_now.json()["task_id"]
    detail = client.get(f"/api/tasks/{task_id}", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["status"] in {"queued", "running", "completed"}

    paused = client.patch(
        f"/api/schedules/{schedule_id}", json={"enabled": False}, headers=headers
    )
    assert paused.status_code == 200
    assert paused.json()["enabled"] is False

    removed = client.delete(f"/api/schedules/{schedule_id}", headers=headers)
    assert removed.status_code == 200
    assert client.get("/api/schedules", headers=headers).json()["items"] == []


def test_prompt_versions_and_rollback(client: TestClient) -> None:
    headers = auth_headers(client)
    payload = {
        "key": "p1_prompt",
        "name": "P1 Prompt",
        "template": "hello {{name}}",
        "agent_id": "general_chat",
        "variables_json": '["name"]',
        "tags": "[]",
    }
    created = client.post("/api/prompts", json=payload, headers=headers)
    assert created.status_code == 200
    prompt_id = created.json()["id"]

    updated = client.put(
        f"/api/prompts/{prompt_id}",
        json={**payload, "template": "hello v2 {{name}}"},
        headers=headers,
    )
    assert updated.status_code == 200
    assert updated.json()["version"] == 2

    versions = client.get(f"/api/prompts/{prompt_id}/versions", headers=headers)
    assert versions.status_code == 200
    items = versions.json()["items"]
    assert [item["version"] for item in items] == [2, 1]

    rolled = client.post(
        f"/api/prompts/{prompt_id}/rollback", json={"version": 1}, headers=headers
    )
    assert rolled.status_code == 200
    assert rolled.json()["rolled_back_to"] == 1
    detail = client.get(f"/api/prompts/{prompt_id}", headers=headers)
    assert detail.json()["template"] == "hello {{name}}"
    assert detail.json()["version"] == 3


def test_artifact_download_and_path_guard(
    client: TestClient, tmp_path, monkeypatch
) -> None:
    import asyncio

    from app.infra.stores.artifact_store import FileArtifactStore

    headers = auth_headers(client)
    created = client.post(
        "/api/tasks",
        json={
            "agent_id": "general_chat",
            "input": {"content": "artifact"},
            "tier": "scheduled",
            "scheduled_at": "2099-01-01T00:00:00Z",
        },
        headers={**headers, "Idempotency-Key": "artifact-task"},
    )
    task_id = created.json()["task_id"]

    root = tmp_path / "artifacts"
    monkeypatch.setattr("app.api.routes.artifacts._ARTIFACT_ROOT", root.resolve())

    async def seed():
        from app.db import repo

        task = await repo.get_task(task_id)
        run = await repo.create_run(
            task_id=task.id,
            agent_id=task.agent_id,
            agent_version="0.1.0",
            model_profile=None,
            input_data={},
            timeout_s=60,
        )
        store = FileArtifactStore(root_dir=root)
        return await store.save(run.id, "batch_report", "# report", {"ok": True})

    ref = asyncio.run(seed())

    listing = client.get(f"/api/tasks/{task_id}/artifacts", headers=headers)
    assert listing.status_code == 200
    items = listing.json()["items"]
    assert len(items) == 1
    assert items[0]["artifact_id"] == ref.artifact_id
    assert items[0]["size"] > 0

    download = client.get(f"/api/artifacts/{ref.artifact_id}/download", headers=headers)
    assert download.status_code == 200
    assert download.content == b"# report"

    preview = client.get(
        f"/api/artifacts/{ref.artifact_id}", params={"preview": "true"}, headers=headers
    )
    assert preview.status_code == 200
    assert preview.json()["preview"] == "# report"

    # 越界路径必须被拒绝
    async def tamper():
        from app.db.session import get_session_factory
        import sqlalchemy as sa

        async with get_session_factory()() as session:
            await session.execute(
                sa.text("UPDATE artifacts SET storage_path = '/etc/passwd' WHERE id = :id"),
                {"id": ref.artifact_id},
            )
            await session.commit()

    asyncio.run(tamper())
    blocked = client.get(f"/api/artifacts/{ref.artifact_id}/download", headers=headers)
    assert blocked.status_code == 400
