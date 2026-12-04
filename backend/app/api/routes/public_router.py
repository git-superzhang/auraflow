"""公共路由决策接口。"""

from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from app.api.deps import require_api_key
from app.api.errors import ApiError
from app.api.public_protocol import call_context, request_id, use_call_context
from app.services import quota
from app.services.api_keys import ApiKeyPrincipal

router = APIRouter(prefix="/v1/router", tags=["public_router"])


class PublicRouteRequest(BaseModel):
    input: str = Field(min_length=1)
    state: str | None = None
    task: str | None = None
    tenant: str | None = None
    include_trace: bool = False
    allow_writeback: bool = False


@router.post("/route")
async def route(
    body: PublicRouteRequest,
    request: Request,
    principal: ApiKeyPrincipal = Depends(require_api_key),
) -> dict[str, Any]:
    principal.authorize("router:write")
    task = body.task or "general_chat"
    principal.authorize_task(task)
    principal.authorize_tenant(body.tenant)
    state = body.state or body.input
    req_id = request_id(request)
    started = time.monotonic()
    lease = await quota.acquire(principal)
    try:
        ctx = call_context(request, principal)
        with use_call_context(ctx):
            result = await request.app.state.router_service.route(
                state,
                task=task,
                tenant=body.tenant,
                include_trace=body.include_trace,
                # 公共调用默认不写回；显式请求也必须服从现有信任/阈值规则。
                allow_writeback=body.allow_writeback,
            )
        data = result.model_dump()
        data["request_id"] = req_id
        if not body.include_trace:
            data.pop("trace", None)
        from sqlalchemy import func, select

        from app.db.models import ModelCallLog
        from app.db.session import get_session_factory

        async with get_session_factory()() as session:
            usage_row = await session.execute(
                select(
                    func.coalesce(func.sum(ModelCallLog.prompt_tokens + ModelCallLog.completion_tokens), 0),
                    func.coalesce(func.sum(ModelCallLog.cost_amount), 0.0),
                    func.max(ModelCallLog.estimated),
                ).where(
                    ModelCallLog.api_key_id == principal.id,
                    ModelCallLog.request_id == req_id,
                    ModelCallLog.status == "ok",
                )
            )
            tokens, amount, estimated = usage_row.one()
        await quota.record_request(
            principal,
            operation="router.route",
            status_code=200,
            elapsed_ms=int((time.monotonic() - started) * 1000),
            request_id=req_id,
            tokens=int(tokens or 0),
            amount=float(amount or 0.0),
            estimated=bool(estimated),
            registry_key=str(data.get("model") or ""),
        )
        return data
    except ApiError:
        raise
    finally:
        await lease.release()
