"""API 路由：模型调用日志查询（P7 §5.7）。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from app.api.deps import require_user
from app.schemas.gateway import (
    ModelCallListResponse,
    ModelCallLogResponse,
    ModelCallStatsResponse,
)

router = APIRouter(
    prefix="/api/model-calls",
    tags=["model_calls"],
    dependencies=[Depends(require_user)],
)


@router.get("", response_model=ModelCallListResponse)
async def list_model_calls(
    request: Request,
    limit: int = Query(default=100, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    provider_key: str | None = None,
    registry_key: str | None = None,
    status: str | None = None,
    source: str | None = None,
    run_id: str | None = None,
    since: str | None = None,
) -> ModelCallListResponse:
    """分页查询模型调用日志。"""
    gateway = request.app.state.model_gateway
    items = await gateway.recorder.query(
        limit=limit,
        offset=offset,
        provider_key=provider_key,
        registry_key=registry_key,
        status=status,
        source=source,
        run_id=run_id,
        since=since,
    )
    from app.db import repo

    total = await repo.count_model_call_logs(
        provider_key=provider_key,
        registry_key=registry_key,
        status=status,
        source=source,
        run_id=run_id,
        since=since,
    )

    return ModelCallListResponse(
        items=[ModelCallLogResponse(**item) for item in items],
        total=total,
    )


@router.get("/stats", response_model=ModelCallStatsResponse)
async def model_call_stats(
    request: Request,
    since: str | None = None,
) -> ModelCallStatsResponse:
    """模型调用统计（RED 口径）。"""
    gateway = request.app.state.model_gateway
    stats = await gateway.recorder.stats(since=since)
    return ModelCallStatsResponse(**stats)
