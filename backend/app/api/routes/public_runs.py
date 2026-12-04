"""公共 Agent/Workflow Runs：复用 TaskService、Orchestrator 与现有事件。"""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import require_api_key
from app.api.errors import ApiError
from app.api.public_protocol import request_id
from app.api.sse import format_sse
from app.db import repo
from app.db.repo import json_loads
from app.infra.event_emitter import DbEventEmitter
from app.schemas.task import TaskCreateRequest
from app.services.api_keys import ApiKeyPrincipal

router = APIRouter(prefix="/v1", tags=["public_runs"])

_PUBLIC_TASK_STATUS = {
    "queued": "queued",
    "scheduled": "queued",
    "running": "running",
    "completed": "succeeded",
    "failed": "failed",
    "cancelled": "cancelled",
}


class AgentRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    input: dict[str, Any] = Field(default_factory=dict)
    timeout_s: int = Field(default=600, ge=1, le=86_400)


class WorkflowRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    input: dict[str, Any] = Field(default_factory=dict)


def _authorize_model_fields(principal: ApiKeyPrincipal, value: dict[str, Any]) -> None:
    """只检查显式模型选择字段，避免把批处理数据中的同名字段误判为模型覆盖。"""
    model = value.get("model")
    if isinstance(model, str) and model:
        principal.authorize_model(model)
    overrides = value.get("model_overrides")
    if isinstance(overrides, dict):
        # CallContext.model_overrides 以逻辑角色为键、registry key 为值。
        for item in overrides.values():
            if isinstance(item, str) and item:
                principal.authorize_model(item)


def _owned(task: Any, principal: ApiKeyPrincipal) -> None:
    if task is None or (task.api_key_id != principal.id and "admin" not in principal.scopes):
        raise ApiError("not_found", message="Run 不存在")


async def _owned_task(task_id: str, principal: ApiKeyPrincipal) -> Any:
    task = await repo.get_task(task_id)
    _owned(task, principal)
    return task


async def _run_resource(task: Any, req_id: str) -> dict[str, Any]:
    from app.services.run_usage import task_usage

    run = await repo.latest_run(task.id)
    output = None
    error = task.last_error
    if run is not None:
        output = json_loads(run.output_json, None)
        error = run.error_type or error
    usage = await task_usage(task.id, run.id if run is not None else None)
    return {
        "id": task.id,
        "object": "agent.run",
        "status": _PUBLIC_TASK_STATUS.get(task.status, task.status),
        "agent_id": task.agent_id,
        "output": output if task.status == "completed" else None,
        "error": error,
        "usage": usage,
        "created_at": task.created_at,
        "finished_at": task.finished_at,
        "request_id": req_id,
        "cancel_requested": bool(task.cancel_requested),
    }


@router.post("/agents/{agent_id}/runs", status_code=202)
async def create_agent_run(
    agent_id: str,
    body: AgentRunRequest,
    request: Request,
    principal: ApiKeyPrincipal = Depends(require_api_key),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    principal.authorize("agents:run")
    principal.authorize_agent(agent_id)
    _authorize_model_fields(principal, body.input)
    registry = request.app.state.registry
    try:
        spec = registry.get_spec(agent_id)
    except Exception as exc:
        raise ApiError("not_found", message="Agent 不存在") from exc
    try:
        spec.input_schema.model_validate(body.input)
    except Exception as exc:
        raise ApiError("validation_error", message=f"input 不符合 Agent schema: {exc}") from exc

    service = request.app.state.task_service
    payload = TaskCreateRequest(agent_id=agent_id, input=body.input, tier="background", timeout_s=body.timeout_s)
    summary, created = await service.create(
        payload,
        idempotency_key=idempotency_key,
        source="public_api",
        api_key_id=principal.id,
        idempotency_scope=principal.id,
    )
    task = await repo.get_task(summary["task_id"])
    assert task is not None
    resource = await _run_resource(task, request_id(request))
    return JSONResponse(resource, status_code=202 if created else 200)


@router.get("/runs/{run_id}")
async def get_run(
    run_id: str,
    request: Request,
    principal: ApiKeyPrincipal = Depends(require_api_key),
) -> dict:
    principal.authorize("runs:read")
    task = await _owned_task(run_id, principal)
    if "admin" not in principal.scopes and task.agent_id not in principal.allowed_agents and principal.allowed_agents:
        raise ApiError("not_found", message="Run 不存在")
    return await _run_resource(task, request_id(request))


@router.post("/runs/{run_id}/cancel")
async def cancel_run(
    run_id: str,
    request: Request,
    principal: ApiKeyPrincipal = Depends(require_api_key),
) -> dict:
    principal.authorize("agents:run")
    task = await _owned_task(run_id, principal)
    principal.authorize_agent(task.agent_id)
    result = await request.app.state.task_service.cancel(task.id)
    refreshed = await repo.get_task(task.id)
    assert refreshed is not None
    resource = await _run_resource(refreshed, request_id(request))
    resource["cancel_result"] = result.get("status")
    return resource


@router.get("/runs/{run_id}/events")
async def run_events(
    run_id: str,
    request: Request,
    after_seq: int = Query(default=0, ge=0),
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
    principal: ApiKeyPrincipal = Depends(require_api_key),
):
    principal.authorize("runs:read")
    if last_event_id:
        try:
            after_seq = max(int(last_event_id), 0)
        except ValueError:
            after_seq = 0
    task = await _owned_task(run_id, principal)
    if principal.allowed_agents:
        principal.authorize_agent(task.agent_id)
    run = await repo.latest_run(task.id)
    if run is None:
        raise ApiError("not_found", message="Run 尚无事件流")
    emitter = getattr(request.app.state, "event_emitter", None)
    if emitter is None:
        emitter = request.app.state.worker.emitter

    async def generate():
        seq = after_seq
        idle_rounds = 0
        while True:
            records = await repo.list_event_records("run", run.id, after_seq=seq)
            for record in records:
                seq = record.seq
                payload = json_loads(record.payload, {})
                # 公共事件不暴露内部数据库细节，只保留稳定字段。
                public_payload = {
                    "run_id": run.id,
                    "task_id": task.id,
                    "status": payload.get("status") or record.event_type,
                    "seq": record.seq,
                }
                if "result" in payload:
                    public_payload["output"] = payload["result"]
                if "message" in payload:
                    public_payload["message"] = payload["message"]
                event_name = {
                    "run_started": "run.started",
                    "run_completed": "run.completed",
                    "error": "run.failed",
                    "warning": "run.warning",
                }.get(record.event_type, record.event_type)
                yield format_sse(event_name, record.seq, public_payload)
                if record.event_type in {"run_completed", "error"}:
                    return
            current = await repo.get_task(task.id)
            if current is not None and current.status in {"completed", "failed", "cancelled"} and not records:
                return
            idle_rounds += 1
            if idle_rounds > 3600:  # 约 1 小时，避免永久占用小主机连接
                return
            await emitter.wait("run", run.id, timeout=1.0)

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"X-Event-Protocol-Version": "1.0", "Cache-Control": "no-cache"},
    )


# ---- Workflow Runs ----


@router.post("/workflows/{workflow_id}/runs", status_code=202)
async def create_workflow_run(
    workflow_id: str,
    body: WorkflowRunRequest,
    request: Request,
    principal: ApiKeyPrincipal = Depends(require_api_key),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    principal.authorize("workflows:run")
    principal.authorize_workflow(workflow_id)
    _authorize_model_fields(principal, body.input)
    workflow = await repo.get_workflow(workflow_id)
    if workflow is None:
        raise ApiError("not_found", message="Workflow 不存在")
    if idempotency_key:
        existing = await repo.get_workflow_run_by_public_key(principal.id, idempotency_key)
        if existing is not None:
            if existing.workflow_id != workflow_id or json_loads(existing.input_json, {}) != body.input:
                raise ApiError("idempotency_conflict")
            return JSONResponse(
                await _workflow_resource(existing, request_id(request)),
                status_code=200,
            )
    # 幂等键存入输入元数据之外的专用字段，迁移在本任务补充。
    orchestrator = request.app.state.orchestrator
    result = await orchestrator.run(
        workflow_id,
        body.input,
        api_key_id=principal.id,
        idempotency_key=idempotency_key,
    )
    row = await repo.get_workflow_run(result["run_id"])
    assert row is not None
    return JSONResponse(
        await _workflow_resource(row, request_id(request)),
        status_code=200 if result.get("replayed") else 202,
    )


async def _workflow_resource(row: Any, req_id: str) -> dict[str, Any]:
    from app.services.run_usage import workflow_step_output, workflow_usage

    status = "succeeded" if row.status == "completed" else row.status
    steps = await repo.list_step_runs(row.id)
    output = await workflow_step_output(steps) if row.status == "completed" else None
    usage = await workflow_usage([step.task_id for step in steps if step.task_id])
    return {
        "id": row.id,
        "object": "workflow.run",
        "status": status,
        "workflow_id": row.workflow_id,
        "output": output,
        "error": row.error,
        "usage": usage,
        "current_step_seq": row.current_step_seq,
        "cancel_requested": bool(row.cancel_requested),
        "created_at": row.started_at,
        "finished_at": row.finished_at,
        "request_id": req_id,
    }


@router.get("/workflow-runs/{run_id}")
async def get_workflow_run(
    run_id: str,
    request: Request,
    principal: ApiKeyPrincipal = Depends(require_api_key),
) -> dict:
    principal.authorize("runs:read")
    row = await repo.get_workflow_run(run_id)
    if row is None or (getattr(row, "api_key_id", None) != principal.id and "admin" not in principal.scopes):
        raise ApiError("not_found", message="Workflow Run 不存在")
    return await _workflow_resource(row, request_id(request))


@router.post("/workflow-runs/{run_id}/cancel")
async def cancel_workflow_run(
    run_id: str,
    request: Request,
    principal: ApiKeyPrincipal = Depends(require_api_key),
) -> dict:
    principal.authorize("workflows:run")
    row = await repo.get_workflow_run(run_id)
    if row is None or (getattr(row, "api_key_id", None) != principal.id and "admin" not in principal.scopes):
        raise ApiError("not_found", message="Workflow Run 不存在")
    result = await request.app.state.orchestrator.cancel(run_id)
    refreshed = await repo.get_workflow_run(run_id)
    assert refreshed is not None
    resource = await _workflow_resource(refreshed, request_id(request))
    resource["cancel_result"] = result.get("status")
    return resource
