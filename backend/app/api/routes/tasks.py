"""Task 路由（docs/04-接口/API.md §6）。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, Depends, Header, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse

from app.api.deps import get_task_service, require_user
from app.api.sse import stream_scope_events
from app.db import repo
from app.schemas.task import TaskCreateRequest

router = APIRouter(prefix="/api/tasks", tags=["tasks"])

_RUN_TERMINAL = {"succeeded", "failed", "cancelled"}


@router.post("", status_code=201)
async def create_task(
    body: TaskCreateRequest,
    request: Request,
    service=Depends(get_task_service),
    _user: dict = Depends(require_user),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> JSONResponse:
    """创建任务并入队；幂等命中返回 200 与首次结果。

    P8：body 带 workflow_id 时走编排（Orchestrator），返回 202。
    """
    if body.workflow_id:
        orchestrator = getattr(request.app.state, "orchestrator", None)
        if orchestrator is None:
            return JSONResponse(
                {"code": "internal", "message": "编排服务未就绪"}, status_code=503
            )
        result = await orchestrator.run(body.workflow_id, body.input)
        return JSONResponse(result, status_code=202)
    summary, created = await service.create(body, idempotency_key=idempotency_key)
    return JSONResponse(summary, status_code=201 if created else 200)


@router.get("")
async def list_tasks(
    service=Depends(get_task_service),
    _user: dict = Depends(require_user),
    status: str | None = Query(default=None),
    agent_id: str | None = Query(default=None),
    tier: str | None = Query(default=None),
    schedule_id: str | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> dict:
    """任务分页列表。"""
    return await service.list(
        status=status,
        agent_id=agent_id,
        tier=tier,
        schedule_id=schedule_id,
        limit=limit,
        offset=offset,
    )


@router.get("/queue")
async def queue_snapshot(
    service=Depends(get_task_service),
    _user: dict = Depends(require_user),
) -> dict:
    """P8：内存队列有序快照（可视化：位次 / tier / 优先级 / 已等待秒数）。"""
    items = service.queue_snapshot()
    return {"items": items, "total": len(items)}


@router.post("/{task_id}/jump")
async def jump_task(
    task_id: str,
    service=Depends(get_task_service),
    _user: dict = Depends(require_user),
) -> dict:
    """P8：插队——排队任务提升到同 tier 队首；定时任务仅调整落库优先级。"""
    return await service.jump(task_id)


@router.patch("/{task_id}")
async def patch_task(
    task_id: str,
    body: dict = Body(...),
    service=Depends(get_task_service),
    _user: dict = Depends(require_user),
) -> dict:
    """P8：调整 priority 并重排队列。"""
    if "priority" not in body:
        return JSONResponse(
            {"code": "validation_error", "message": "仅支持 priority 字段"}, status_code=400
        )
    try:
        priority = int(body["priority"])
    except (TypeError, ValueError):
        return JSONResponse(
            {"code": "validation_error", "message": "priority 必须是整数"}, status_code=400
        )
    return await service.update_priority(task_id, priority)


@router.delete("/{task_id}")
async def delete_task(
    task_id: str,
    service=Depends(get_task_service),
    _user: dict = Depends(require_user),
) -> dict:
    """删除终态任务，并级联清理 Run/步骤/产物/断点/事件/批处理台账。"""
    return await service.delete(task_id)


@router.get("/{task_id}/artifacts")
async def list_task_artifacts(
    task_id: str,
    service=Depends(get_task_service),
    _user: dict = Depends(require_user),
) -> dict:
    """产物列表：类型、大小、创建时间与下载地址。"""
    await service.detail(task_id)  # 不存在时 404
    rows = await repo.list_artifacts_for_task(task_id)
    items: list[dict[str, Any]] = []
    for row in rows:
        path = Path(row["storage_path"])
        items.append(
            {
                "artifact_id": row["artifact_id"],
                "run_id": row["run_id"],
                "kind": row["kind"],
                "content_hash": row["content_hash"],
                "size": path.stat().st_size if path.is_file() else 0,
                "meta": row["meta"],
                "created_at": row["created_at"],
                "download_url": f"/api/artifacts/{row['artifact_id']}/download",
            }
        )
    return {"items": items, "total": len(items)}


@router.get("/{task_id}/batch-items")
async def list_task_batch_items(
    task_id: str,
    service=Depends(get_task_service),
    _user: dict = Depends(require_user),
    status: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> dict:
    """批处理台账：按状态筛选 + 分页，附各状态汇总。"""
    await service.detail(task_id)  # 不存在时 404
    items, total = await repo.list_batch_items(
        task_id, status=status, limit=limit, offset=offset
    )
    summary = await repo.batch_item_summary(task_id)
    return {
        "items": items,
        "total": total,
        "limit": limit,
        "offset": offset,
        "summary": summary,
    }


@router.post("/{task_id}/batch-items/retry-failed")
async def retry_failed_batch_items(
    task_id: str,
    service=Depends(get_task_service),
    _user: dict = Depends(require_user),
) -> dict:
    """重置全部 failed 条目为 pending，并重新执行任务（已完成项不重复）。"""
    return await service.retry_batch_items(task_id)


@router.post("/{task_id}/batch-items/{item_key}/retry")
async def retry_single_batch_item(
    task_id: str,
    item_key: str,
    service=Depends(get_task_service),
    _user: dict = Depends(require_user),
) -> dict:
    """重置单个 failed 条目并重新执行任务。"""
    return await service.retry_batch_items(task_id, item_key=item_key)


@router.get("/{task_id}")
async def get_task(
    task_id: str,
    service=Depends(get_task_service),
    _user: dict = Depends(require_user),
) -> dict:
    """任务详情（含 runs / steps）。"""
    return await service.detail(task_id)


@router.get("/{task_id}/events")
async def task_events(
    task_id: str,
    service=Depends(get_task_service),
    _user: dict = Depends(require_user),
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
) -> StreamingResponse:
    """Run scope 的 SSE 事件流；支持 Last-Event-ID 重放。"""
    await service.detail(task_id)  # 不存在时 404

    after_seq = 0
    if last_event_id:
        try:
            after_seq = max(int(last_event_id), 0)
        except ValueError:
            after_seq = 0

    async def generator():
        run_id = await service.latest_run_id(task_id)
        for _ in range(100):
            if run_id is not None:
                break
            await asyncio.sleep(0.1)
            run_id = await service.latest_run_id(task_id)
        if run_id is None:
            return

        async def is_terminal() -> bool:
            run = await repo.get_run(run_id)
            return run is not None and run.status in _RUN_TERMINAL

        async for chunk in stream_scope_events(
            service.worker.emitter,
            "run",
            run_id,
            after_seq=after_seq,
            is_terminal=is_terminal,
        ):
            yield chunk

    return StreamingResponse(
        generator(),
        media_type="text/event-stream",
        headers={
            "X-Event-Protocol-Version": "1.0",
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
        },
    )


@router.post("/{task_id}/cancel")
async def cancel_task(
    task_id: str,
    service=Depends(get_task_service),
    _user: dict = Depends(require_user),
) -> dict:
    """取消排队中/运行中的任务；终态返回 409 task_not_cancellable。"""
    return await service.cancel(task_id)


@router.post("/{task_id}/runs/{run_id}/resume")
async def resume_run(
    task_id: str,
    run_id: str,
    service=Depends(get_task_service),
    _user: dict = Depends(require_user),
) -> dict:
    """基于 checkpoint 恢复 Run；无 checkpoint 返回 409。"""
    return await service.resume_run(task_id, run_id)
