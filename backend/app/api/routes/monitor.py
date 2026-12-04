"""API 路由：监控概览 + 告警（P7 §9）。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from app.api.deps import require_user
from app.services.monitor import fetch_monitor_overview

router = APIRouter(
    prefix="/api/monitor",
    tags=["monitor"],
    dependencies=[Depends(require_user)],
)


@router.get("/overview")
async def monitor_overview(request: Request) -> dict:
    """平台监控总览：Lane 状态、调用统计、运行任务、健康告警。"""
    gateway = request.app.state.model_gateway

    # Lane 快照
    lanes = gateway.lanes.snapshot_all().values()

    # 调用统计
    stats = await gateway.recorder.stats()

    # 汇总
    return await fetch_monitor_overview(list(lanes), stats)


@router.get("/alerts")
async def monitor_alerts(request: Request) -> dict:
    """仅返回当前告警列表（用于 SSE 推送源）。"""
    gateway = request.app.state.model_gateway
    lanes = gateway.lanes.snapshot_all().values()
    stats = await gateway.recorder.stats()
    overview = await fetch_monitor_overview(list(lanes), stats)
    return {"alerts": overview["alerts"], "ts": overview["ts"]}
