"""API 路由：单次 WorkflowRun 查询、取消与失败步重试（P1-6）。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request

from app.api.deps import require_user
from app.db import repo
from app.db.repo import json_loads

router = APIRouter(
    prefix="/api/workflow-runs",
    tags=["workflow_runs"],
    dependencies=[Depends(require_user)],
)


def _orchestrator(request: Request):
    orchestrator = getattr(request.app.state, "orchestrator", None)
    if orchestrator is None:
        raise HTTPException(
            status_code=503, detail={"code": "internal", "message": "编排服务未就绪"}
        )
    return orchestrator


@router.get("/{run_id}")
async def get_workflow_run(run_id: str, request: Request) -> dict:
    """单 Run 详情：步骤状态 + 子任务输出/错误/耗时。"""
    orchestrator = _orchestrator(request)
    data = await orchestrator.get_run(run_id)
    if data is None:
        raise HTTPException(
            status_code=404, detail={"code": "not_found", "message": "编排运行不存在"}
        )

    tasks = []
    for step in data.get("steps", []):
        task_id = step.get("task_id")
        if not task_id:
            continue
        task = await repo.get_task(str(task_id))
        if task is None:
            continue
        run = await repo.latest_run(task.id)
        tasks.append(
            {
                "task_id": task.id,
                "step_seq": step.get("seq"),
                "agent_id": task.agent_id,
                "status": task.status,
                "created_at": task.created_at,
                "started_at": task.started_at,
                "finished_at": task.finished_at,
                "error_type": run.error_type if run else None,
                "output": json_loads(run.output_json, None) if run and run.output_json else None,
            }
        )
    data["tasks"] = tasks
    step_rows = await repo.list_step_runs(run_id)
    data["step_runs"] = [
        {
            "seq": row.seq,
            "step_type": row.step_type,
            "agent_id": row.agent_id,
            "task_id": row.task_id,
            "status": row.status,
            "input": json_loads(row.input_json, {}),
            "output": json_loads(row.output_json, None) if row.output_json else None,
            "error": row.error,
            "attempt": row.attempt,
            "started_at": row.started_at,
            "finished_at": row.finished_at,
            "duration_ms": row.duration_ms,
        }
        for row in step_rows
    ]
    return data


@router.get("/{run_id}/diagnose")
async def diagnose_workflow_run(run_id: str, request: Request) -> dict:
    data = await _orchestrator(request).diagnose_run(run_id)
    if data is None:
        raise HTTPException(
            status_code=404, detail={"code": "not_found", "message": "编排运行不存在"}
        )
    return data


@router.post("/{run_id}/cancel")
async def cancel_workflow_run(run_id: str, request: Request) -> dict:
    return await _orchestrator(request).cancel(run_id)


@router.post("/{run_id}/retry")
async def retry_workflow_run(run_id: str, request: Request) -> dict:
    """从失败步骤重试，返回新的 run_id。"""
    return await _orchestrator(request).retry(run_id)
