"""P3：API Key 管理、鉴权、配额、成本与公共协议测试。"""

from __future__ import annotations

import asyncio
import base64
import json
import struct

import pytest
from fastapi.testclient import TestClient

from app.api.security import hash_password
from app.config import get_config
from app.db import repo
from app.infra.model_types import ModelOutput, TokenDelta
from app.main import app


@pytest.fixture
def client(temp_db, monkeypatch):
    cfg = get_config()
    monkeypatch.setattr(cfg, "api_key_pepper", "test-pepper-at-least-16-bytes")
    monkeypatch.setattr(cfg, "jwt_secret", "unit-test-secret")
    original_hash = cfg.admin_password_hash
    cfg.admin_password_hash = hash_password("secret")
    with TestClient(app) as test_client:
        yield test_client
    cfg.admin_password_hash = original_hash


def _admin(client):
    response = client.post("/api/auth/login", json={"username": "admin", "password": "secret"})
    assert response.status_code == 200
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def _create_key(client, **overrides):
    body = {
        "name": "internal",
        "scopes": ["models:read", "chat:write", "embeddings:write", "router:write", "agents:run", "runs:read"],
    }
    body.update(overrides)
    response = client.post("/api/api-keys", json=body, headers=_admin(client))
    assert response.status_code == 201, response.text
    return response.json()


def test_api_key_only_plaintext_once_and_scope_enforced(client):
    created = _create_key(client, allowed_models=["allowed-model"])
    secret = created["api_key"]
    assert secret.startswith("afk_") and secret not in str(created.get("key_hash", ""))

    listing = client.get("/api/api-keys", headers=_admin(client)).json()
    assert "api_key" not in listing["items"][0]
    assert "key_hash" not in listing["items"][0]

    headers = {"Authorization": f"Bearer {secret}"}
    assert client.get("/v1/models", headers=headers).status_code == 200
    forbidden = client.post(
        "/v1/chat/completions", headers=headers,
        json={"model": "other-model", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert forbidden.status_code == 403
    assert forbidden.json()["error"]["code"] == "api_key_model_forbidden"

    assert client.get("/v1/models").status_code == 401
    assert client.get("/v1/models", headers={"Authorization": "Bearer bad"}).status_code == 401
    # 普通 API Key 不能调用管理员接口。
    assert client.get("/api/api-keys", headers=headers).status_code == 401

    revoked = client.post(f"/api/api-keys/{created['id']}/revoke", headers=_admin(client))
    assert revoked.status_code == 200 and revoked.json()["revoked_at"]
    assert client.get("/v1/models", headers=headers).status_code == 401


def test_missing_pepper_fails_closed(client, monkeypatch):
    monkeypatch.setattr(get_config(), "api_key_pepper", None)
    response = client.post("/api/api-keys", json={"name": "x"}, headers=_admin(client))
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "api_key_pepper_missing"


def test_rpm_and_budget_rejected_before_gateway(client):
    created = _create_key(client, rpm_limit=1, token_budget=10)
    headers = {"Authorization": f"Bearer {created['api_key']}"}

    async def seed_model():
        provider = await repo.create_model_provider(
            key="p", name="p", type="openai_compat", base_url="http://model.invalid"
        )
        await repo.create_registered_model(
            key="m", provider_id=provider.id, model_id="m", role="general",
            input_cost_per_million=2.0, output_cost_per_million=4.0,
        )

    asyncio.run(seed_model())

    class Gateway:
        async def complete(self, *args, **kwargs):
            return ModelOutput(text="ok", prompt_tokens=5, completion_tokens=2, model="m")

    client.app.state.model_gateway = Gateway()
    first = client.post(
        "/v1/chat/completions", headers=headers,
        json={"model": "m", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 1},
    )
    assert first.status_code == 200, first.text
    second = client.post(
        "/v1/chat/completions", headers=headers,
        json={"model": "m", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 1},
    )
    assert second.status_code == 429
    assert second.json()["error"]["code"] in {"api_key_quota_exceeded", "api_key_budget_exceeded"}


def test_concurrent_limit_slot_release_and_tpm(client):
    created = _create_key(client, concurrent_limit=1, tpm_limit=10)

    class Gateway:
        async def complete(self, *args, **kwargs):
            return ModelOutput(text="ok", prompt_tokens=1, completion_tokens=1, model="m")

    client.app.state.model_gateway = Gateway()

    async def scenario():
        from app.services import quota
        from app.services.api_keys import ApiKeyPrincipal

        principal = ApiKeyPrincipal(
            id=created["id"], name="c", subject="", tenant_id="default",
            concurrent_limit=1, tpm_limit=10,
        )
        lease = await quota.acquire(principal, estimated_tokens=5)
        with pytest.raises(Exception) as exc:
            await quota.acquire(principal, estimated_tokens=1)
        assert getattr(exc.value, "code", "") == "api_key_quota_exceeded"
        await lease.release()
        await lease.release()  # 幂等释放，不重复扣减其他请求的槽位
        second = await quota.acquire(principal, estimated_tokens=5)
        await second.release()

        await quota.record_request(
            principal, operation="test", status_code=200, elapsed_ms=1,
            tokens=8, request_id="usage-1",
        )
        with pytest.raises(Exception) as tpm_exc:
            await quota.acquire(principal, estimated_tokens=3)
        assert getattr(tpm_exc.value, "code", "") == "api_key_quota_exceeded"

    asyncio.run(scenario())


def test_budget_policy_and_period_reset(temp_db):
    async def scenario():
        from app.services.api_keys import ApiKeyPrincipal
        from app.services.quota import _reset_if_new_period, authorize_candidate
        from app.infra.providers.base import ResolvedModel

        principal = ApiKeyPrincipal(id="budget-key", name="b", subject="", tenant_id="default")
        row = await repo.create_api_key({
            "name": "b", "key_prefix": "afk_test", "key_hash": "x",
            "token_budget": 10, "spent_tokens": 10, "budget_policy": "reject",
            "budget_period": "total", "budget_period_start": "2000-01-01T00:00:00+00:00",
        })
        principal.id = row.id
        stored = await repo.get_api_key(row.id)
        assert stored.spent_tokens == 10 and stored.token_budget == 10
        model = ResolvedModel(
            key="cloud", model_id="cloud", display_name="cloud", role="general",
            provider_key="cloud", provider_type="openai_compat", base_url="https://x",
        )
        with pytest.raises(Exception) as exc:
            await authorize_candidate(principal, model)
        assert getattr(exc.value, "code", "") == "api_key_budget_exceeded"

        await repo.update_api_key(row.id, budget_policy="local_only")
        local = ResolvedModel(
            key="local", model_id="local", display_name="local", role="general",
            provider_key="local", provider_type="ollama", base_url="http://localhost",
        )
        await authorize_candidate(principal, local)  # 本地候选允许
        with pytest.raises(Exception):
            await authorize_candidate(principal, model)  # 云端仍拒绝

        await repo.update_api_key(row.id, budget_policy="allow_overage")
        await authorize_candidate(principal, model)

        await repo.update_api_key(
            row.id, budget_period="month", budget_period_start="2000-01-01T00:00:00+00:00"
        )
        refreshed = await repo.get_api_key(row.id)
        await _reset_if_new_period(row.id, refreshed)
        reset = await repo.get_api_key(row.id)
        assert reset.spent_tokens == 0
        assert reset.budget_period_start != "2000-01-01T00:00:00+00:00"

    asyncio.run(scenario())


def test_public_chat_usage_and_openai_error(client):
    created = _create_key(client)
    headers = {"Authorization": f"Bearer {created['api_key']}"}

    class Gateway:
        async def complete(self, target, messages, options_override=None):
            return ModelOutput(text="hello", prompt_tokens=3, completion_tokens=2, model="actual")

    client.app.state.model_gateway = Gateway()
    response = client.post(
        "/v1/chat/completions", headers=headers,
        json={"model": "m", "messages": [{"role": "user", "content": "hi"}], "top_p": 0.5},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["model"] == "actual"
    assert body["usage"] == {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}
    assert response.headers["X-AuraFlow-Request-Id"]

    invalid = client.post(
        "/v1/chat/completions", headers=headers,
        json={"model": "m", "messages": [{"role": "tool", "content": "x"}]},
    )
    assert invalid.status_code == 400
    assert invalid.json()["error"]["code"] == "validation_error"
    assert invalid.json()["error"]["request_id"]

    unsupported = client.post(
        "/v1/embeddings", headers=headers,
        json={"model": "m", "input": "hi", "dimensions": 8},
    )
    assert unsupported.status_code == 400
    assert unsupported.json()["error"]["code"] == "validation_error"


def test_public_chat_stream_contract_and_after_output_error(client):
    created = _create_key(client)
    headers = {"Authorization": f"Bearer {created['api_key']}"}

    class Gateway:
        async def stream(self, target, messages, options_override=None):
            yield TokenDelta(delta="he", model="actual")
            yield TokenDelta(delta="llo", prompt_tokens=3, completion_tokens=2, model="actual")

    client.app.state.model_gateway = Gateway()
    with client.stream(
        "POST", "/v1/chat/completions", headers=headers,
        json={
            "model": "m", "stream": True,
            "messages": [{"role": "user", "content": "hi"}],
            "stream_options": {"include_usage": True},
        },
    ) as response:
        assert response.status_code == 200
        raw = response.read().decode()
    events = [
        json.loads(line[6:])
        for line in raw.splitlines()
        if line.startswith("data: ") and line != "data: [DONE]"
    ]
    assert len(events) >= 5
    assert {event["id"] for event in events} == {f"chatcmpl-{event['id'].removeprefix('chatcmpl-')}" for event in events}
    assert len({event["id"] for event in events}) == 1
    assert len({event["created"] for event in events}) == 1
    assert events[0]["choices"][0]["delta"] == {"role": "assistant"}
    assert events[-1]["usage"] == {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}
    finish = next(event for event in events if event["choices"] and event["choices"][0]["finish_reason"])
    assert finish["choices"][0]["finish_reason"] == "stop"
    assert raw.rstrip().endswith("data: [DONE]")

    class BrokenAfterOutput:
        async def stream(self, target, messages, options_override=None):
            yield TokenDelta(delta="partial", model="actual")
            raise RuntimeError("upstream broke")

    client.app.state.model_gateway = BrokenAfterOutput()
    with client.stream(
        "POST", "/v1/chat/completions", headers=headers,
        json={"model": "m", "stream": True, "messages": [{"role": "user", "content": "hi"}]},
    ) as response:
        broken = response.read().decode()
    assert "event: error" in broken
    error_data = next(
        json.loads(line[6:]) for line in broken.splitlines()
        if line.startswith("data: ") and '"error"' in line
    )
    assert error_data["error"]["code"] == "stream_after_output"
    assert error_data["error"]["after_output"] is True


def test_public_chat_stream_fallback_before_first_output(client):
    """首有效输出前的网关 fallback 对客户端仍是同一条完整 SSE 流。"""
    created = _create_key(client)
    headers = {"Authorization": f"Bearer {created['api_key']}"}

    class FallbackGateway:
        """模拟 ModelGateway 在首个对外 yield 前完成主/备候选切换。"""

        def __init__(self):
            self.attempts: list[str] = []

        async def stream(self, target, messages, options_override=None):
            self.attempts.append("primary")
            # 真实网关在此捕获首输出前的 NetworkError 并继续 fallback；
            # test_model_gateway.py 已覆盖该内部行为。
            self.attempts.append("backup")
            yield TokenDelta(delta="from-backup", prompt_tokens=1, completion_tokens=2, model="backup")

    gateway = FallbackGateway()
    client.app.state.model_gateway = gateway
    with client.stream(
        "POST", "/v1/chat/completions", headers=headers,
        json={"model": "m", "stream": True, "messages": [{"role": "user", "content": "hi"}]},
    ) as response:
        assert response.status_code == 200
        raw = response.read().decode()
    assert gateway.attempts == ["primary", "backup"]
    assert "from-backup" in raw
    assert "[DONE]" in raw


def test_stream_disconnect_closes_upstream_and_releases_lease(client):
    created = _create_key(client)

    class Request:
        class State:
            request_id = "disconnect-request"

        state = State()

        async def is_disconnected(self):
            return True

    class Gateway:
        def __init__(self):
            self.closed = False

        async def stream(self, *args, **kwargs):
            try:
                yield TokenDelta(delta="partial", model="m")
            finally:
                self.closed = True

    class Lease:
        def __init__(self):
            self.released = 0

        async def release(self):
            self.released += 1

    from app.api.public_protocol import call_context
    from app.api.routes.public_v1 import _stream_chat_with_lease
    from app.infra.gateway.context import get_current_context
    from app.services.api_keys import ApiKeyPrincipal

    principal = ApiKeyPrincipal(
        id=created["id"], name="disconnect", subject="", tenant_id="default"
    )
    gateway = Gateway()
    lease = Lease()

    async def scenario():
        ctx = call_context(Request(), principal)  # type: ignore[arg-type]
        # request_id 从 request.state 读取；用简单包装补齐。
        ctx.request_id = "disconnect-request"
        before = get_current_context()
        chunks = []
        async for chunk in _stream_chat_with_lease(
            Request(), gateway, "m", [], {}, ctx, principal,
            "disconnect-request", False, lease, 0,
        ):
            chunks.append(chunk)
        assert get_current_context() is before
        assert gateway.closed is True
        assert lease.released == 1
        assert not any("[DONE]" in chunk for chunk in chunks)

    asyncio.run(scenario())


def test_public_tool_messages_and_embedding_base64(client):
    created = _create_key(client)
    headers = {"Authorization": f"Bearer {created['api_key']}"}
    seen = {}

    class Gateway:
        async def complete(self, target, messages, options_override=None):
            seen["messages"] = messages
            seen["options"] = options_override
            from app.infra.model_types import ToolCall, ToolCallFunction
            return ModelOutput(
                text="", model="actual",
                tool_calls=[ToolCall(id="call_1", function=ToolCallFunction(name="http"))],
            )

        async def embed(self, target, texts):
            return [[1.0, 2.5]]

    client.app.state.model_gateway = Gateway()
    tools = [{"type": "function", "function": {"name": "http", "parameters": {"type": "object"}}}]
    response = client.post(
        "/v1/chat/completions", headers=headers,
        json={
            "model": "m",
            "messages": [
                {"role": "assistant", "content": None, "tool_calls": [{
                    "id": "call_1", "type": "function",
                    "function": {"name": "http", "arguments": "{}"},
                }]},
                {"role": "tool", "tool_call_id": "call_1", "content": "ok"},
            ],
            "tools": tools, "tool_choice": "auto",
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["choices"][0]["finish_reason"] == "tool_calls"
    assert seen["messages"][1].tool_call_id == "call_1"
    assert seen["options"]["tools"] == tools

    streaming_tools = client.post(
        "/v1/chat/completions", headers=headers,
        json={"model": "m", "stream": True, "tools": tools,
              "messages": [{"role": "user", "content": "hi"}]},
    )
    assert streaming_tools.status_code == 400
    assert streaming_tools.json()["error"]["code"] == "validation_error"

    embedded = client.post(
        "/v1/embeddings", headers=headers,
        json={"model": "m", "input": ["a"], "encoding_format": "base64"},
    )
    assert embedded.status_code == 200, embedded.text
    encoded = embedded.json()["data"][0]["embedding"]
    values = struct.unpack("<2f", base64.b64decode(encoded))
    assert values == (1.0, 2.5)
