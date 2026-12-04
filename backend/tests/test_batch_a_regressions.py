"""批次 A 回归：开放模型列表、管理路由鉴权与监控快照。"""

from __future__ import annotations

import asyncio

from fastapi.testclient import TestClient

from app.db import repo
from app.infra.gateway.lane import BreakerState, InFlightCall, LaneSnapshot
from app.main import app
from app.services.monitor import evaluate_alerts


def _token(client: TestClient) -> dict[str, str]:
    response = client.post(
        "/api/auth/login", json={"username": "admin", "password": "admin123"}
    )
    assert response.status_code == 200
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def test_management_routes_require_jwt() -> None:
    """新增统一认证的路由不能匿名访问；/v1 在 API Key 前也要求管理员 JWT。"""
    with TestClient(app) as client:
        paths = [
            "/v1/models",
            "/api/gateway/lanes",
            "/api/model-calls",
            "/api/monitor/overview",
            "/api/prompts",
            "/api/agent-configs",
            "/api/workflows",
        ]
        for path in paths:
            response = client.get(path)
            assert response.status_code == 401, path


def test_v1_models_filters_disabled(temp_db, monkeypatch) -> None:
    """只返回模型和 Provider 都启用的注册项，并使用真实 Provider key。"""
    from app.config import get_config

    monkeypatch.setattr(get_config(), "api_key_pepper", "test-pepper-at-least-16-bytes")
    async def seed() -> None:
        enabled = await repo.create_model_provider(
            key="p-enabled", name="enabled", type="openai_compat",
            base_url="https://example.invalid", enabled=True,
        )
        disabled = await repo.create_model_provider(
            key="p-disabled", name="disabled", type="ollama",
            base_url="http://localhost:11434", enabled=False,
        )
        await repo.create_registered_model(
            key="gpt-enabled", provider_id=enabled.id, model_id="gpt-test",
            display_name="GPT", role="general", enabled=True,
        )
        await repo.create_registered_model(
            key="gpt-disabled-model", provider_id=enabled.id, model_id="gpt-off",
            display_name="OFF", role="general", enabled=False,
        )
        await repo.create_registered_model(
            key="ollama-hidden", provider_id=disabled.id, model_id="llama",
            display_name="Hidden", role="general", enabled=True,
        )

    asyncio.run(seed())
    from app.services.api_keys import generate_secret

    raw, prefix, digest = generate_secret()

    async def create_key() -> None:
        await repo.create_api_key({
            "name": "test", "key_prefix": prefix, "key_hash": digest,
            "scopes_json": '["models:read"]',
        })

    asyncio.run(create_key())
    with TestClient(app) as client:
        response = client.get("/v1/models", headers={"Authorization": f"Bearer {raw}"})
    assert response.status_code == 200
    data = response.json()["data"]
    assert [item["id"] for item in data] == ["gpt-enabled"]
    assert data[0]["owned_by"] == "p-enabled"


def test_model_role_change_can_explicitly_clear_dim(temp_db) -> None:
    """embedding 改普通角色时必须显式清空 dim，普通 null 仍表示不修改。"""
    async def seed() -> None:
        provider = await repo.create_model_provider(
            key="p1", name="p1", type="ollama", base_url="http://localhost:11434"
        )
        await repo.create_registered_model(
            key="embed-1", provider_id=provider.id, model_id="embed",
            display_name="embed", role="embedding", dim=768,
        )

    asyncio.run(seed())
    with TestClient(app) as client:
        headers = _token(client)
        rejected = client.patch(
            "/api/model-registry/embed-1", headers=headers, json={"role": "general"}
        )
        assert rejected.status_code == 400
        changed = client.patch(
            "/api/model-registry/embed-1",
            headers=headers,
            json={"role": "general", "clear_fields": ["dim"]},
        )
        assert changed.status_code == 200
    body = changed.json()
    assert body["role"] == "general"
    assert body["dim"] is None


def test_monitor_accepts_lane_snapshot_lists() -> None:
    """waiting/in_flight 是列表时不能再与整数比较。"""
    snapshot = LaneSnapshot(
        key="p1",
        max_concurrency=1,
        in_flight=[],
        waiting=[],
        paused=False,
        paused_reason="",
        breaker_state=BreakerState.CLOSED,
        breaker_failure_count=0,
        breaker_total_count=0,
        queue_size=0,
    )
    alerts = evaluate_alerts([snapshot], tasks_running=1, stats={})
    assert not any(a.code == "lane_queue_backlog" for a in alerts)
    assert not any(a.code == "idle_system" for a in alerts)
