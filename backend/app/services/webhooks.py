"""单进程 Webhook 投递器：outbox → endpoint delivery → HMAC POST。"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import time
from typing import Any

import httpx

from app.config import get_config
from app.db import repo
from app.db.base import utc_after, utcnow_iso
from app.infra.gateway.context import CallContext, CallSource, Priority, use_call_context
from app.services.network_guard import validate_public_http_url

logger = logging.getLogger(__name__)
TERMINAL_EVENTS = {"run.completed", "run.failed", "run.cancelled", "workflow.completed", "workflow.failed", "workflow.cancelled"}


def sign_payload(secret: str, timestamp: str, event_id: str, body: bytes) -> str:
    message = f"{timestamp}.{event_id}.".encode() + body
    return hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()


def _event_enabled(events: list[str], event_type: str) -> bool:
    return not events or "*" in events or event_type in events


class WebhookDispatcher:
    def __init__(self) -> None:
        self._task: asyncio.Task | None = None
        self._stopping = False
        self._client: httpx.AsyncClient | None = None

    async def start(self) -> None:
        if self._task is not None:
            return
        self._stopping = False
        self._client = httpx.AsyncClient(timeout=10.0, follow_redirects=False)
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self._stopping = True
        if self._task is not None:
            self._task.cancel()
            with __import__("contextlib").suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def _loop(self) -> None:
        while not self._stopping:
            try:
                await self.dispatch_pending()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning("webhook_dispatch_loop_error", exc_info=exc)
            await asyncio.sleep(2.0)

    async def dispatch_pending(self, limit: int = 20) -> int:
        delivered = 0
        for event in await repo.list_pending_outbox(limit):
            endpoints = await repo.list_webhook_endpoints(enabled_only=True)
            subscribed = [
                endpoint for endpoint in endpoints
                if _event_enabled(json.loads(endpoint.events_json or "[]"), event.event_type)
            ]
            existing = await repo.list_event_deliveries(event.id)
            by_endpoint = {item.endpoint_id: item for item in existing}
            for endpoint in subscribed:
                delivery = by_endpoint.get(endpoint.id)
                if delivery is not None and delivery.status in {"succeeded", "dead"}:
                    continue
                if delivery is None:
                    delivery = await repo.create_webhook_delivery(endpoint.id, event.id)
                if delivery.next_retry_at and delivery.next_retry_at > utcnow_iso():
                    continue
                await self.deliver(endpoint, event, delivery)

            current = await repo.list_event_deliveries(event.id)
            subscribed_ids = {endpoint.id for endpoint in subscribed}
            by_endpoint = {item.endpoint_id: item for item in current if item.endpoint_id in subscribed_ids}
            if not subscribed or all(
                endpoint.id in by_endpoint
                and by_endpoint[endpoint.id].status in {"succeeded", "dead"}
                for endpoint in subscribed
            ):
                await repo.mark_outbox_delivered(event.id)
                delivered += 1
        return delivered

    async def deliver(self, endpoint: Any, event: Any, delivery: Any) -> bool:
        cfg = get_config()
        try:
            validate_public_http_url(
                endpoint.url,
                allow_private=cfg.get_bool("webhook.allow_private", False),
            )
        except Exception as exc:  # noqa: BLE001
            await repo.update_webhook_delivery(
                delivery.id, status="failed", last_error=str(exc), response_status=None
            )
            return False

        body = json.dumps(
            {
                "id": event.id,
                "event": event.event_type,
                "created_at": event.created_at,
                "data": json.loads(event.payload_json or "{}"),
            },
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        timestamp = str(int(time.time()))
        signature = sign_payload(endpoint.secret, timestamp, event.id, body)
        headers = {
            "Content-Type": "application/json",
            "X-AuraFlow-Event": event.event_type,
            "X-AuraFlow-Event-Id": event.id,
            "X-AuraFlow-Timestamp": timestamp,
            "X-AuraFlow-Signature": f"sha256={signature}",
            "Idempotency-Key": event.id,
        }
        attempt = int(delivery.attempt or 0) + 1
        try:
            response = await self._client.post(endpoint.url, content=body, headers=headers)  # type: ignore[union-attr]
            if 200 <= response.status_code < 300 and len(response.content) <= 1_000_000:
                await repo.update_webhook_delivery(
                    delivery.id,
                    status="succeeded",
                    attempt=attempt,
                    response_status=response.status_code,
                    last_error=None,
                    next_retry_at=None,
                )
                return True
            error = f"HTTP {response.status_code}"
            status_code = response.status_code
        except (httpx.HTTPError, asyncio.TimeoutError) as exc:
            error = type(exc).__name__
            status_code = None

        max_attempts = cfg.get_int("webhook.max_attempts", 6)
        if attempt >= max_attempts:
            status = "dead"
            next_retry = None
        else:
            status = "pending"
            delay = min(2 ** min(attempt, 6), 300)
            next_retry = utc_after(delay)
        await repo.update_webhook_delivery(
            delivery.id,
            status=status,
            attempt=attempt,
            response_status=status_code,
            last_error=error[-2000:],
            next_retry_at=next_retry,
        )
        return False

    async def replay(self, delivery_id: str) -> None:
        deliveries = await repo.list_webhook_deliveries(limit=500)
        delivery = next((item for item in deliveries if item.id == delivery_id), None)
        if delivery is None:
            raise ValueError("delivery not found")
        endpoint = await repo.get_webhook_endpoint(delivery.endpoint_id)
        if endpoint is None or not endpoint.enabled:
            raise ValueError("endpoint disabled or missing")
        # 重放沿用 event_id；新建 attempt 记录，保留原投递历史。
        new_delivery = await repo.create_webhook_delivery(endpoint.id, delivery.event_id)
        event = await repo.get_outbox_event(delivery.event_id)
        if event is not None:
            await self.deliver(endpoint, event, new_delivery)
