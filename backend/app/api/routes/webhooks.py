"""管理员 Webhook 端点与投递记录。"""

from __future__ import annotations

import secrets
from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from app.api.deps import require_user
from app.api.errors import ApiError
from app.db import repo
from app.services.network_guard import validate_public_http_url

router = APIRouter(prefix="/api/webhooks", tags=["webhooks"], dependencies=[Depends(require_user)])


class WebhookCreate(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    url: str
    events: list[str] = Field(default_factory=list)
    enabled: bool = True
    secret: str | None = Field(default=None, min_length=1, max_length=128)


class WebhookUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    url: str | None = None
    events: list[str] | None = None
    enabled: bool | None = None
    secret: str | None = Field(default=None, min_length=1, max_length=128)


def _serialize(row, secret: str | None = None) -> dict:
    import json

    data = {
        "id": row.id,
        "name": row.name,
        "url": row.url,
        "events": json.loads(row.events_json or "[]"),
        "enabled": row.enabled,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }
    if secret is not None:
        data["secret"] = secret
    return data


@router.get("")
async def list_webhooks() -> dict:
    rows = await repo.list_webhook_endpoints()
    return {"items": [_serialize(row) for row in rows], "total": len(rows)}


@router.post("", status_code=201)
async def create_webhook(body: WebhookCreate) -> dict:
    from app.config import get_config

    validate_public_http_url(body.url, allow_private=get_config().get_bool("webhook.allow_private", False))
    secret = body.secret or secrets.token_urlsafe(32)
    row = await repo.create_webhook_endpoint({
        "name": body.name,
        "url": body.url,
        "secret": secret,
        "events_json": repo.json_dumps(body.events),
        "enabled": body.enabled,
    })
    # 自定义 secret 也只在创建响应返回；列表、更新响应均不回显。
    return _serialize(row, secret)


@router.patch("/{endpoint_id}")
async def update_webhook(endpoint_id: str, body: WebhookUpdate) -> dict:
    row = await repo.get_webhook_endpoint(endpoint_id)
    if row is None:
        raise ApiError("not_found", message="Webhook 不存在")
    # 所有字段均不可为 null；显式 null 与未提供一样忽略，避免把非空列写成 NULL。
    fields = body.model_dump(exclude_unset=True, exclude_none=True)
    if "url" in fields:
        from app.config import get_config

        validate_public_http_url(fields["url"], allow_private=get_config().get_bool("webhook.allow_private", False))
    if "events" in fields:
        fields["events_json"] = repo.json_dumps(fields.pop("events"))
    updated = await repo.update_webhook_endpoint(endpoint_id, **fields)
    return _serialize(updated or row)


@router.delete("/{endpoint_id}")
async def delete_webhook(endpoint_id: str) -> dict:
    row = await repo.update_webhook_endpoint(endpoint_id, enabled=False)
    if row is None:
        raise ApiError("not_found", message="Webhook 不存在")
    return {"id": endpoint_id, "disabled": True}


@router.get("/deliveries")
async def list_deliveries(
    endpoint_id: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
) -> dict:
    rows = await repo.list_webhook_deliveries(endpoint_id, limit)
    return {
        "items": [
            {
                "id": row.id,
                "endpoint_id": row.endpoint_id,
                "event_id": row.event_id,
                "attempt": row.attempt,
                "status": row.status,
                "next_retry_at": row.next_retry_at,
                "response_status": row.response_status,
                "last_error": row.last_error,
                "created_at": row.created_at,
                "updated_at": row.updated_at,
            }
            for row in rows
        ],
        "total": len(rows),
    }


@router.post("/deliveries/{delivery_id}/replay")
async def replay_delivery(delivery_id: str) -> dict:
    dispatcher = getattr(router, "dispatcher", None)
    if dispatcher is None:
        from app.main import app

        dispatcher = app.state.webhook_dispatcher
    try:
        await dispatcher.replay(delivery_id)
    except ValueError as exc:
        raise ApiError("not_found", message=str(exc)) from exc
    return {"delivery_id": delivery_id, "replayed": True}
