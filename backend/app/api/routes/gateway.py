"""API 路由：模型网关状态与控制（P7 §5 + P8 队列控制）。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request

from app.api.deps import require_user
from app.infra.gateway.context import CallContext
from app.infra.gateway.lane import CallNotFound, Lane
from app.schemas.gateway import (
    CallActionResponse,
    LaneCallItem,
    LanePauseRequest,
    LaneSnapshotResponse,
    LaneState,
)

router = APIRouter(
    prefix="/api/gateway",
    tags=["gateway"],
    dependencies=[Depends(require_user)],
)


def _to_call_item(req_id: str, ctx: CallContext | None, *,
                  acquired_at: float | None = None,
                  enqueued_at: float | None = None,
                  priority: int = 2) -> LaneCallItem:
    return LaneCallItem(
        req_id=req_id,
        priority=priority,
        acquired_at=acquired_at,
        enqueued_at=enqueued_at,
        source=ctx.source if ctx else None,
        agent_id=ctx.agent_id if ctx else None,
        task_id=ctx.task_id if ctx else None,
        run_id=ctx.run_id if ctx else None,
    )


def _to_state(request: Request, lane_key: str) -> LaneState | None:
    gateway = request.app.state.model_gateway
    lane: Lane = gateway.lanes.get_or_create(lane_key)
    snap = lane.snapshot()

    in_flight_items = [
        _to_call_item(
            r.req_id, r.ctx,
            acquired_at=r.acquired_at,
            priority=int(r.priority),
        )
        for r in snap.in_flight
    ]
    waiting_items = [
        _to_call_item(
            r.req_id, r.ctx,
            enqueued_at=r.enqueued_at,
            priority=int(r.priority),
        )
        for r in snap.waiting
    ]

    return LaneState(
        key=snap.key,
        max_concurrency=snap.max_concurrency,
        in_flight=len(snap.in_flight),
        waiting=len(snap.waiting),
        paused=snap.paused,
        paused_reason=snap.paused_reason,
        breaker_state=snap.breaker_state.value,
        breaker_failure_count=snap.breaker_failure_count,
        breaker_total_count=snap.breaker_total_count,
        estimated_wait_s=snap.estimated_wait_s,
        interactive_pending=snap.has_realtime_waiting,
        in_flight_items=in_flight_items,
        waiting_items=waiting_items,
    )


@router.get("/lanes", response_model=LaneSnapshotResponse)
async def list_lanes(request: Request) -> LaneSnapshotResponse:
    """列出所有已知 Lane 的状态快照。"""
    gateway = request.app.state.model_gateway
    states = []
    for key in gateway.lanes.lane_keys():
        state = _to_state(request, key)
        if state:
            states.append(state)
    # 按 provider_key 排序
    states.sort(key=lambda s: s.key)
    return LaneSnapshotResponse(lanes=states)


@router.get("/lanes/{key}", response_model=LaneState)
async def get_lane(key: str, request: Request) -> LaneState:
    """单 Lane 状态。"""
    state = _to_state(request, key)
    if state is None:
        raise HTTPException(status_code=404, detail=f"Lane not found: {key}")
    return state


@router.post("/lanes/{key}/pause", response_model=LaneState)
async def pause_lane(key: str, body: LanePauseRequest, request: Request) -> LaneState:
    """暂停 Lane（不再放行新调用，在途正常完成）。"""
    gateway = request.app.state.model_gateway
    lane = gateway.lanes.get_or_create(key)
    lane.pause(body.reason)
    state = _to_state(request, key)
    assert state is not None
    return state


@router.post("/lanes/{key}/resume", response_model=LaneState)
async def resume_lane(key: str, request: Request) -> LaneState:
    """恢复 Lane。"""
    gateway = request.app.state.model_gateway
    lane = gateway.lanes.get_or_create(key)
    lane.resume()
    state = _to_state(request, key)
    assert state is not None
    return state


# ---- P8：队列控制 ----


@router.post("/lanes/{key}/calls/{req_id}/cancel", response_model=CallActionResponse)
async def cancel_call(key: str, req_id: str, request: Request) -> CallActionResponse:
    """取消一次排队中或在途的调用。

    排队中 → 请求方会收到 CallCancelled；
    在途 → 当前 asyncio.Task 被 cancel，ModelGateway 写 status=cancelled 日志。
    """
    gateway = request.app.state.model_gateway
    lane: Lane = gateway.lanes.get_or_create(key)
    ok = lane.cancel(req_id)
    if not ok:
        raise HTTPException(status_code=404, detail=f"Call not found: {req_id}")
    return CallActionResponse(
        success=True,
        req_id=req_id,
        lane_key=key,
        message="已触发取消" if ok else "未找到调用",
    )


@router.post("/lanes/{key}/calls/{req_id}/preempt", response_model=CallActionResponse)
async def preempt_call(key: str, req_id: str, request: Request) -> CallActionResponse:
    """插队执行：把目标调用优先级提升到 REALTIME，必要时挤掉在途最低优先级的调用。"""
    gateway = request.app.state.model_gateway
    lane: Lane = gateway.lanes.get_or_create(key)
    ok = lane.preempt(req_id)
    if not ok:
        raise HTTPException(status_code=404, detail=f"Call not found in waiting queue: {req_id}")
    return CallActionResponse(
        success=True,
        req_id=req_id,
        lane_key=key,
        message="已插队执行",
    )
