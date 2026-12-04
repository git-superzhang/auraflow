"""P3 Webhook 签名、重试、SSRF 与事务 outbox 测试。"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest

from app.api.security import create_access_token
from app.config import get_config
from app.db import repo
from app.services.webhooks import WebhookDispatcher, sign_payload


def test_signature_uses_event_id_and_timestamp():
    body = b'{"id":"evt_1"}'
    signature = sign_payload("secret", "1700000000", "evt_1", body)
    expected = hmac.new(b"secret", b"1700000000.evt_1." + body, hashlib.sha256).hexdigest()
    assert hmac.compare_digest(signature, expected)


def test_private_webhook_url_blocked(tmp_path):
    from app.services.network_guard import validate_public_http_url
    from app.api.errors import ApiError

    with pytest.raises(ApiError):
        validate_public_http_url("http://127.0.0.1:8080/hook")
    with pytest.raises(ApiError):
        validate_public_http_url("file:///etc/passwd")
    validate_public_http_url("http://127.0.0.1:8080/hook", allow_private=True)


def test_outbox_is_written_with_terminal_run(temp_db):
    async def scenario():
        task = await repo.create_task(
            idempotency_key=repo.new_id(), task_type="dummy", agent_id="dummy",
            input_data={}, api_key_id="key-1",
        )
        assert await repo.claim_task(task.id, "w1", 60)
        run = await repo.create_run(
            task_id=task.id, agent_id="dummy", agent_version="1",
            model_profile=None, input_data={}, timeout_s=30, lease_owner="w1",
        )
        await repo.update_run(run.id, status="running")
        ok = await repo.finish_task_and_run(task.id, run.id, "w1", "completed", output_json='{"ok":true}')
        assert ok is True
        events = await repo.list_pending_outbox()
        assert len(events) == 1
        assert events[0].event_type == "run.completed"
        assert events[0].api_key_id == "key-1"
        payload = json.loads(events[0].payload_json)
        assert payload["run_id"] == run.id and payload["output"] == {"ok": True}

    asyncio.run(scenario())


class _RecordingHandler(BaseHTTPRequestHandler):
    """只记录 POST 原始字节并返回 204；不访问任何外部服务。"""

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 约定
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        self.server.received.append({  # type: ignore[attr-defined]
            "path": self.path,
            "body": body,
            "headers": {key.lower(): value for key, value in self.headers.items()},
        })
        self.send_response(204)
        self.end_headers()

    def log_message(self, format: str, *args) -> None:
        return


@contextmanager
def _local_receiver():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _RecordingHandler)
    server.received = []  # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address[:2]
        yield f"http://{host}:{port}/hook", server.received  # type: ignore[attr-defined]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


async def _add_test_event() -> str:
    from app.db.session import get_session_factory

    async with get_session_factory()() as session:
        event = await repo.add_outbox_event(
            session,
            event_type="run.completed",
            resource_type="run",
            resource_id="run-http-local",
            payload={"ok": True},
        )
        await session.commit()
        return event.id


def test_delivery_retries_then_succeeds(temp_db, monkeypatch):
    async def scenario():
        endpoint = await repo.create_webhook_endpoint({
            "name": "hook", "url": "https://receiver.invalid/hook", "secret": "s",
            "events_json": '["run.completed"]',
        })
        from sqlalchemy import update

        from app.db.models import EventOutbox
        from app.db.session import get_session_factory

        async with get_session_factory()() as session:
            event = await repo.add_outbox_event(
                session,
                event_type="run.completed", resource_type="run", resource_id="r1", payload={"ok": True},
            )
            await session.commit()
            event_id = event.id

        event = await repo.get_outbox_event(event_id)
        assert event is not None
        delivery = await repo.create_webhook_delivery(endpoint.id, event.id)
        dispatcher = WebhookDispatcher()
        calls = []

        class Response:
            status_code = 500
            content = b""

        async def post(url, content, headers):
            calls.append(headers)
            return Response()

        dispatcher._client = type("Client", (), {"post": staticmethod(post)})()
        monkeypatch.setattr("app.services.webhooks.validate_public_http_url", lambda *a, **k: endpoint.url)
        assert await dispatcher.deliver(endpoint, event, delivery) is False
        failed = (await repo.list_webhook_deliveries())[0]
        assert failed.status == "pending" and failed.attempt == 1 and failed.next_retry_at

        class OkResponse(Response):
            status_code = 204

        async def post_ok(url, content, headers):
            return OkResponse()

        dispatcher._client = type("Client", (), {"post": staticmethod(post_ok)})()
        second = await repo.create_webhook_delivery(endpoint.id, event.id)
        assert await dispatcher.deliver(endpoint, event, second) is True
        assert calls[0]["X-AuraFlow-Event-Id"] == event.id
        assert calls[0]["X-AuraFlow-Signature"].startswith("sha256=")

    asyncio.run(scenario())


def test_real_http_receiver_verifies_headers_and_replay(temp_db, monkeypatch):
    """真实 loopback HTTP：签名/timestamp/event_id/幂等键、停用与 replay 新 attempt。"""
    from app.main import app

    monkeypatch.setattr(get_config(), "jwt_secret", "webhook-test-secret")
    token = create_access_token("webhook-test-admin", "admin")
    admin_headers = {"Authorization": f"Bearer {token}"}

    async def scenario(receiver_url: str, received: list[dict]) -> None:
        # ASGI 管理请求与投递器共用事件循环；不进入 lifespan，避免后台循环与断言竞争。
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as admin:
            created_response = await admin.post(
                "/api/webhooks",
                headers=admin_headers,
                json={
                    "name": "local-real-http",
                    "url": receiver_url,
                    "events": ["run.completed"],
                    "secret": "whsec_local_test_secret",
                },
            )
            assert created_response.status_code == 201, created_response.text
            created = created_response.json()
            endpoint_id = created["id"]
            assert created["secret"] == "whsec_local_test_secret"

            listed_response = await admin.get("/api/webhooks", headers=admin_headers)
            listed = listed_response.json()["items"]
            assert listed_response.status_code == 200
            assert len(listed) == 1 and "secret" not in listed[0]

            event_id = await _add_test_event()

            # 只注入真实 HTTP 客户端，不启动后台循环；每轮调度均由测试显式触发。
            dispatcher = WebhookDispatcher()
            dispatcher._client = httpx.AsyncClient(
                timeout=10.0, follow_redirects=False, trust_env=False,
            )
            monkeypatch.setattr(app.state, "webhook_dispatcher", dispatcher, raising=False)
            try:
                assert await dispatcher.dispatch_pending() == 1
                succeeded = await repo.list_webhook_deliveries(endpoint_id)
                assert len(succeeded) == 1
                original = succeeded[0]
                assert original.event_id == event_id

                assert len(received) == 1
                request = received[0]
                headers = request["headers"]
                timestamp = headers["x-auraflow-timestamp"]
                assert request["path"] == "/hook"
                assert headers["x-auraflow-event"] == "run.completed"
                assert headers["x-auraflow-event-id"] == event_id
                assert headers["idempotency-key"] == event_id
                assert abs(time.time() - int(timestamp)) <= 60
                expected_signature = "sha256=" + sign_payload(
                    "whsec_local_test_secret", timestamp, event_id, request["body"],
                )
                assert hmac.compare_digest(headers["x-auraflow-signature"], expected_signature)
                payload = json.loads(request["body"])
                assert payload["id"] == event_id and payload["data"] == {"ok": True}

                succeeded = await repo.list_webhook_deliveries(endpoint_id)
                assert len(succeeded) == 1 and succeeded[0].status == "succeeded"
                assert succeeded[0].attempt == 1 and succeeded[0].response_status == 204

                # 首次投递后轮换 secret；更新响应不回显，replay 必须使用新 secret。
                rotated_response = await admin.patch(
                    f"/api/webhooks/{endpoint_id}",
                    headers=admin_headers,
                    json={"secret": "whsec_rotated_test_secret"},
                )
                assert rotated_response.status_code == 200, rotated_response.text
                assert "secret" not in rotated_response.json()

                # replay 走管理路由：沿用 event_id，新建 delivery 并产生第二次真实请求。
                replay_response = await admin.post(
                    f"/api/webhooks/deliveries/{original.id}/replay",
                    headers=admin_headers,
                )
                assert replay_response.status_code == 200, replay_response.text

                assert len(received) == 2
                replay_headers = received[1]["headers"]
                assert replay_headers["x-auraflow-event-id"] == event_id
                assert replay_headers["idempotency-key"] == event_id
                assert received[1]["body"] == request["body"]
                replay_timestamp = replay_headers["x-auraflow-timestamp"]
                replay_signature = "sha256=" + sign_payload(
                    "whsec_rotated_test_secret", replay_timestamp, event_id, received[1]["body"],
                )
                assert hmac.compare_digest(replay_headers["x-auraflow-signature"], replay_signature)

                after_replay = await repo.list_webhook_deliveries(endpoint_id)
                assert len(after_replay) == 2
                replayed = next(row for row in after_replay if row.id != original.id)
                assert replayed.event_id == event_id and replayed.id != original.id
                assert replayed.attempt == 1 and replayed.status == "succeeded"

                # 停用后调度器不再为该端点创建 delivery；直接 replay 也明确拒绝。
                disabled_response = await admin.patch(
                    f"/api/webhooks/{endpoint_id}",
                    headers=admin_headers,
                    json={"enabled": False},
                )
                assert disabled_response.status_code == 200
                assert disabled_response.json()["enabled"] is False
                assert "secret" not in disabled_response.json()

                second_event_id = await _add_test_event()
                assert await dispatcher.dispatch_pending() == 1
                assert await repo.list_pending_outbox() == []
                second_event = await repo.get_outbox_event(second_event_id)
                assert second_event is not None and second_event.status == "delivered"
                assert len(received) == 2
                assert {row.id for row in await repo.list_webhook_deliveries(endpoint_id)} == {
                    row.id for row in after_replay
                }

                blocked_replay = await admin.post(
                    f"/api/webhooks/deliveries/{original.id}/replay",
                    headers=admin_headers,
                )
                assert blocked_replay.status_code == 404
                assert blocked_replay.json()["error"]["code"] == "not_found"
                assert len(received) == 2
            finally:
                await dispatcher._client.aclose()

    with _local_receiver() as (receiver_url, received):
        monkeypatch.setattr(
            get_config(),
            "get_bool",
            lambda key, default=False: True if key == "webhook.allow_private" else default,
        )
        asyncio.run(scenario(receiver_url, received))
