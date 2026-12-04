"""API Key、用量与 Webhook 的专用仓储。

从 `repo.py` 抽出的 P3 边界；函数签名与原兼容包装保持一致。
事务规则：普通读写各自提交；`add_outbox_event` 只加入调用方 Session，
必须与状态变更在同一事务中提交。
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from sqlalchemy import func, select, update

from app.db.base import utcnow_iso
from app.db.models import (
    ApiKey,
    ApiUsage,
    EventOutbox,
    WebhookDelivery,
    WebhookEndpoint,
)
from app.db.session import get_session_factory


def new_id() -> str:
    return uuid.uuid4().hex


__all__ = [
    "create_api_key", "get_api_key", "get_api_key_by_hash", "list_api_keys",
    "update_api_key", "touch_api_key", "insert_api_usage", "list_api_usage",
    "create_webhook_endpoint", "list_webhook_endpoints", "get_webhook_endpoint",
    "update_webhook_endpoint", "add_outbox_event", "list_pending_outbox",
    "get_outbox_event", "mark_outbox_delivered", "create_webhook_delivery",
    "list_event_deliveries", "list_webhook_deliveries", "update_webhook_delivery",
]


async def create_api_key(values: dict[str, Any]) -> ApiKey:
    row = ApiKey(id=new_id(), **values)
    async with get_session_factory()() as session:
        session.add(row)
        await session.commit()
    return row


async def get_api_key(key_id: str) -> ApiKey | None:
    async with get_session_factory()() as session:
        return await session.get(ApiKey, key_id)


async def get_api_key_by_hash(key_hash: str) -> ApiKey | None:
    async with get_session_factory()() as session:
        result = await session.execute(select(ApiKey).where(ApiKey.key_hash == key_hash))
        return result.scalar_one_or_none()


async def list_api_keys() -> list[ApiKey]:
    async with get_session_factory()() as session:
        result = await session.execute(select(ApiKey).order_by(ApiKey.created_at.desc()))
        return list(result.scalars())


async def update_api_key(key_id: str, **fields: Any) -> ApiKey | None:
    fields["updated_at"] = utcnow_iso()
    async with get_session_factory()() as session:
        row = await session.get(ApiKey, key_id)
        if row is None:
            return None
        for name, value in fields.items():
            setattr(row, name, value)
        await session.commit()
        return row


async def touch_api_key(key_id: str, ts: str) -> None:
    async with get_session_factory()() as session:
        await session.execute(update(ApiKey).where(ApiKey.id == key_id).values(last_used_at=ts))
        await session.commit()


async def insert_api_usage(values: dict[str, Any]) -> ApiUsage:
    row = ApiUsage(id=new_id(), ts=utcnow_iso(), **values)
    async with get_session_factory()() as session:
        session.add(row)
        await session.commit()
    return row


async def list_api_usage(
    api_key_id: str | None = None,
    *,
    limit: int = 100,
    offset: int = 0,
    since: str | None = None,
) -> tuple[list[ApiUsage], int]:
    conditions = []
    if api_key_id:
        conditions.append(ApiUsage.api_key_id == api_key_id)
    if since:
        conditions.append(ApiUsage.ts >= since)
    async with get_session_factory()() as session:
        total = int((await session.execute(
            select(func.count()).select_from(ApiUsage).where(*conditions)
        )).scalar_one())
        result = await session.execute(
            select(ApiUsage).where(*conditions)
            .order_by(ApiUsage.ts.desc()).limit(limit).offset(offset)
        )
        return list(result.scalars()), total


async def create_webhook_endpoint(values: dict[str, Any]) -> WebhookEndpoint:
    row = WebhookEndpoint(id=new_id(), **values)
    async with get_session_factory()() as session:
        session.add(row)
        await session.commit()
    return row


async def list_webhook_endpoints(enabled_only: bool = False) -> list[WebhookEndpoint]:
    stmt = select(WebhookEndpoint)
    if enabled_only:
        stmt = stmt.where(WebhookEndpoint.enabled.is_(True))
    async with get_session_factory()() as session:
        rows = await session.execute(stmt.order_by(WebhookEndpoint.created_at.desc()))
        return list(rows.scalars())


async def get_webhook_endpoint(endpoint_id: str) -> WebhookEndpoint | None:
    async with get_session_factory()() as session:
        return await session.get(WebhookEndpoint, endpoint_id)


async def update_webhook_endpoint(endpoint_id: str, **fields: Any) -> WebhookEndpoint | None:
    async with get_session_factory()() as session:
        row = await session.get(WebhookEndpoint, endpoint_id)
        if row is None:
            return None
        for key, value in fields.items():
            setattr(row, key, value)
        row.updated_at = utcnow_iso()
        await session.commit()
        return row


async def add_outbox_event(
    session: Any,
    *,
    event_type: str,
    resource_type: str,
    resource_id: str,
    payload: dict[str, Any],
    api_key_id: str | None = None,
) -> EventOutbox:
    """在调用方已有事务内追加事件，保证状态与通知原子提交。"""
    row = EventOutbox(
        id=new_id(), event_type=event_type, resource_type=resource_type,
        resource_id=resource_id, api_key_id=api_key_id,
        payload_json=json.dumps(payload, ensure_ascii=False),
        available_at=utcnow_iso(), created_at=utcnow_iso(),
    )
    session.add(row)
    return row


async def list_pending_outbox(limit: int = 20) -> list[EventOutbox]:
    now = utcnow_iso()
    async with get_session_factory()() as session:
        rows = await session.execute(
            select(EventOutbox).where(
                EventOutbox.status == "pending", EventOutbox.available_at <= now
            ).order_by(EventOutbox.created_at.asc()).limit(limit)
        )
        return list(rows.scalars())


async def get_outbox_event(event_id: str) -> EventOutbox | None:
    async with get_session_factory()() as session:
        return await session.get(EventOutbox, event_id)


async def mark_outbox_delivered(event_id: str) -> None:
    async with get_session_factory()() as session:
        await session.execute(
            update(EventOutbox).where(EventOutbox.id == event_id).values(
                status="delivered", delivered_at=utcnow_iso()
            )
        )
        await session.commit()


async def create_webhook_delivery(endpoint_id: str, event_id: str) -> WebhookDelivery:
    row = WebhookDelivery(id=new_id(), endpoint_id=endpoint_id, event_id=event_id)
    async with get_session_factory()() as session:
        session.add(row)
        await session.commit()
    return row


async def list_event_deliveries(event_id: str) -> list[WebhookDelivery]:
    async with get_session_factory()() as session:
        result = await session.execute(
            select(WebhookDelivery).where(WebhookDelivery.event_id == event_id)
        )
        return list(result.scalars())


async def list_webhook_deliveries(endpoint_id: str | None = None, limit: int = 100) -> list[WebhookDelivery]:
    stmt = select(WebhookDelivery)
    if endpoint_id:
        stmt = stmt.where(WebhookDelivery.endpoint_id == endpoint_id)
    async with get_session_factory()() as session:
        rows = await session.execute(
            stmt.order_by(WebhookDelivery.created_at.desc()).limit(limit)
        )
        return list(rows.scalars())


async def update_webhook_delivery(delivery_id: str, **fields: Any) -> None:
    fields["updated_at"] = utcnow_iso()
    async with get_session_factory()() as session:
        await session.execute(
            update(WebhookDelivery).where(WebhookDelivery.id == delivery_id).values(**fields)
        )
        await session.commit()
