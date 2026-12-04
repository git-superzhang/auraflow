"""P3 公共 Router 授权与响应契约。"""

from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient

from app.api.security import hash_password
from app.config import get_config
from app.main import app
from app.schemas.router import RouteResult


@pytest.fixture
def client(temp_db, monkeypatch):
    cfg = get_config()
    monkeypatch.setattr(cfg, "api_key_pepper", "test-pepper-at-least-16-bytes")
    monkeypatch.setattr(cfg, "jwt_secret", "unit-test-secret")
    original = cfg.admin_password_hash
    cfg.admin_password_hash = hash_password("secret")
    with TestClient(app) as test_client:
        yield test_client
    cfg.admin_password_hash = original


def test_public_route_scope_task_and_no_writeback(client):
    token = client.post("/api/auth/login", json={"username": "admin", "password": "secret"}).json()["access_token"]
    created = client.post(
        "/api/api-keys",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "name": "router",
            "scopes": ["router:write"],
            "allowed_tasks": ["allowed-task"],
            "allowed_tenants": ["tenant-a"],
        },
    )
    assert created.status_code == 201
    headers = {"Authorization": f"Bearer {created.json()['api_key']}"}

    class Router:
        def __init__(self):
            self.kwargs = None

        async def route(self, state, **kwargs):
            self.kwargs = kwargs
            return RouteResult(
                intent="custom_label", confidence=0.9, probabilities={"custom_label": 0.9},
                fallback=False, source="decision", model="decision-model", elapsed_ms=3,
            )

    router = Router()
    client.app.state.router_service = router
    response = client.post(
        "/v1/router/route", headers=headers,
        json={"input": "hello", "task": "allowed-task", "tenant": "tenant-a"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["intent"] == "custom_label"
    assert body["request_id"]
    assert router.kwargs["allow_writeback"] is False
    assert "trace" not in body

    denied = client.post(
        "/v1/router/route", headers=headers,
        json={"input": "hello", "task": "other-task"},
    )
    assert denied.status_code == 403
    tenant_denied = client.post(
        "/v1/router/route", headers=headers,
        json={"input": "hello", "task": "allowed-task", "tenant": "tenant-b"},
    )
    assert tenant_denied.status_code == 403

    no_scope = client.post(
        "/api/api-keys", headers={"Authorization": f"Bearer {token}"},
        json={"name": "no-scope", "scopes": []},
    ).json()
    forbidden = client.post(
        "/v1/router/route", headers={"Authorization": f"Bearer {no_scope['api_key']}"},
        json={"input": "hello"},
    )
    assert forbidden.status_code == 403


def test_public_route_records_actual_model_usage(client):
    token = client.post("/api/auth/login", json={"username": "admin", "password": "secret"}).json()["access_token"]
    created = client.post(
        "/api/api-keys",
        headers={"Authorization": f"Bearer {token}"},
        json={"name": "router-usage", "scopes": ["router:write"]},
    ).json()
    headers = {"Authorization": f"Bearer {created['api_key']}"}

    class Router:
        async def route(self, state, **kwargs):
            from app.infra.gateway.context import get_current_context
            from app.db import repo

            ctx = get_current_context()
            await repo.insert_model_call_log(_record(ctx))
            return RouteResult(
                intent="chat", confidence=0.8, probabilities={"chat": 0.8},
                fallback=False, source="decision", model="decision-model", elapsed_ms=3,
            )

    def _record(ctx):
        from app.infra.gateway.context import CallRecord
        from app.db.base import utcnow_iso

        return CallRecord(
            call_id="router-call-1", ts_queued=utcnow_iso(), ts_started=utcnow_iso(),
            ts_finished=utcnow_iso(), source="public", priority=1,
            request_id=ctx.request_id, message_id=None, task_id=None, run_id=None,
            agent_id=None, api_key_id=ctx.api_key_id, subject=ctx.subject,
            target="decision", registry_key="decision-model", provider_key="p",
            model_id="m", op="chat", status="ok", attempt=1, error_type=None,
            http_status=None, queue_wait_ms=0, ttft_ms=None, duration_ms=1,
            prompt_tokens=4, completion_tokens=2, tokens_per_sec=None,
            batch_size=None, prompt_preview="", output_preview="", options_json="{}",
            cost_amount=0.01,
        )

    client.app.state.router_service = Router()
    response = client.post(
        "/v1/router/route", headers=headers, json={"input": "hello"}
    )
    assert response.status_code == 200, response.text

    async def usage():
        from app.db import repo
        rows, total = await repo.list_api_usage(created["id"], limit=10, offset=0)
        return rows, total

    rows, total = asyncio.run(usage())
    assert total == 1
    assert rows[0].tokens == 6 and rows[0].amount == pytest.approx(0.01)
