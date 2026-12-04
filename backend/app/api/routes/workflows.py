"""编排路由（P8 §9.3）：workflows CRUD + run。

仅支持顺序步骤 + 条件跳过 + 数据映射；不引入流程引擎。
"""

from __future__ import annotations

import re
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from app.api.deps import get_registry, require_user
from app.db import repo
from app.db.repo import json_loads
from app.domain.agents.registry import UnknownAgentError

router = APIRouter(
    prefix="/api/workflows",
    tags=["workflows"],
    dependencies=[Depends(require_user)],
)

_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9-_]{1,63}$")


def _summary(row: Any, step_count: int | None = None) -> dict[str, Any]:
    data = {
        "id": row.id,
        "key": row.key,
        "name": row.name,
        "description": row.description,
        "enabled": row.enabled,
        "on_failure": row.on_failure,
        "timeout_s": row.timeout_s,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }
    if step_count is not None:
        data["step_count"] = step_count
    return data


def _step_item(row: Any) -> dict[str, Any]:
    return {
        "id": row.id,
        "seq": row.seq,
        "step_type": row.step_type or "agent",
        "agent_id": row.agent_id,
        "code": row.code,
        "config_id": row.config_id,
        "condition": json_loads(row.condition_json, None) if row.condition_json else None,
        "input_map": json_loads(row.input_map_json, {}),
        # P1：步骤级参数与模型覆盖
        "params": json_loads(row.params_json, {}),
        "model_overrides": json_loads(row.model_overrides_json, None)
        if row.model_overrides_json
        else None,
    }


async def _validate_steps(steps: list[dict[str, Any]], registry: Any) -> list[dict[str, Any]]:
    if not isinstance(steps, list) or not steps:
        raise HTTPException(status_code=400, detail={"code": "validation_error", "message": "steps 不能为空"})
    normalized: list[dict[str, Any]] = []
    for index, step in enumerate(steps):
        if not isinstance(step, dict):
            raise HTTPException(
                status_code=400,
                detail={"code": "validation_error", "message": f"step {index} 必须是对象"},
            )
        step_type = str(step.get("step_type") or "agent")
        if step_type not in {"agent", "python"}:
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "validation_error",
                    "message": f"step {index} step_type 仅支持 agent / python",
                },
            )
        condition = step.get("condition")
        if condition is not None and not isinstance(condition, dict):
            raise HTTPException(
                status_code=400,
                detail={"code": "validation_error", "message": f"step {index} condition 必须是对象"},
            )
        input_map = step.get("input_map") or {}
        if not isinstance(input_map, dict):
            raise HTTPException(
                status_code=400,
                detail={"code": "validation_error", "message": f"step {index} input_map 必须是对象"},
            )
        params = step.get("params") or {}
        if not isinstance(params, dict):
            raise HTTPException(
                status_code=400,
                detail={"code": "validation_error", "message": f"step {index} params 必须是对象"},
            )
        model_overrides = step.get("model_overrides")
        if model_overrides is not None and not isinstance(model_overrides, dict):
            raise HTTPException(
                status_code=400,
                detail={
                    "code": "validation_error",
                    "message": f"step {index} model_overrides 必须是对象",
                },
            )

        if step_type == "python":
            code = step.get("code")
            if not isinstance(code, str) or not code.strip():
                raise HTTPException(
                    status_code=400,
                    detail={
                        "code": "validation_error",
                        "message": f"step {index}（python）缺少 code",
                    },
                )
            normalized.append(
                {
                    "seq": int(step.get("seq", index)),
                    "step_type": "python",
                    "agent_id": "",
                    "code": code,
                    "config_id": None,
                    "condition": condition,
                    "input_map": {},
                    "params": {},
                    "model_overrides": None,
                }
            )
            continue

        if not step.get("agent_id"):
            raise HTTPException(
                status_code=400,
                detail={"code": "validation_error", "message": f"step {index} 缺少 agent_id"},
            )
        agent_id = str(step["agent_id"])
        try:
            registry.get_spec(agent_id)
        except UnknownAgentError:
            raise HTTPException(
                status_code=400,
                detail={"code": "validation_error", "message": f"Agent 不存在: {agent_id}"},
            ) from None
        config_id = step.get("config_id")
        if config_id:
            config = await repo.get_agent_config(str(config_id))
            if config is None:
                raise HTTPException(
                    status_code=400,
                    detail={"code": "validation_error", "message": f"配置实例不存在: {config_id}"},
                )
            if config.agent_id != agent_id:
                raise HTTPException(
                    status_code=400,
                    detail={"code": "validation_error", "message": f"配置 {config_id} 不属于 Agent {agent_id}"},
                )
        normalized.append(
            {
                "seq": int(step.get("seq", index)),
                "step_type": "agent",
                "agent_id": agent_id,
                "code": None,
                "config_id": str(config_id) if config_id else None,
                "condition": condition,
                "input_map": input_map,
                "params": params,
                "model_overrides": model_overrides,
            }
        )
    return normalized


@router.get("")
async def list_workflows(request: Request) -> dict:
    rows = await repo.list_workflows()
    items = []
    for row in rows:
        steps = await repo.list_workflow_steps(row.id)
        items.append(_summary(row, step_count=len(steps)))
    return {"items": items, "total": len(items)}


@router.post("", status_code=201)
async def create_workflow(
    body: dict,
    request: Request,
    registry=Depends(get_registry),
) -> dict:
    name = str(body.get("name") or "").strip()
    if not name:
        raise HTTPException(
            status_code=400,
            detail={"code": "validation_error", "message": "name 必填"},
        )
    key = str(body.get("key") or "").strip() or f"wf-{uuid.uuid4().hex[:12]}"
    if not _KEY_RE.match(key):
        raise HTTPException(
            status_code=400,
            detail={"code": "validation_error", "message": "key 仅允许小写字母/数字/-/_，长度 2-64"},
        )
    if await repo.get_workflow_by_key(key) is not None:
        raise HTTPException(status_code=409, detail={"code": "conflict", "message": f"key 已存在: {key}"})
    steps = await _validate_steps(body.get("steps") or [], registry)

    on_failure = str(body.get("on_failure") or "stop")
    if on_failure not in {"stop", "continue"}:
        raise HTTPException(
            status_code=400,
            detail={"code": "validation_error", "message": "on_failure 仅支持 stop / continue"},
        )

    row = await repo.create_workflow(
        key=key,
        name=name,
        description=str(body.get("description") or ""),
        enabled=bool(body.get("enabled", True)),
        on_failure=on_failure,
        timeout_s=int(body.get("timeout_s") or 1800),
    )
    await repo.replace_workflow_steps(row.id, steps)
    return {"id": row.id, "key": row.key, "step_count": len(steps)}


@router.get("/{workflow_id}")
async def get_workflow(workflow_id: str) -> dict:
    row = await repo.get_workflow(workflow_id)
    if row is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "编排不存在"})
    steps = await repo.list_workflow_steps(workflow_id)
    data = _summary(row, step_count=len(steps))
    data["steps"] = [_step_item(s) for s in steps]
    return data


@router.put("/{workflow_id}")
async def update_workflow(
    workflow_id: str,
    body: dict,
    request: Request,
    registry=Depends(get_registry),
) -> dict:
    row = await repo.get_workflow(workflow_id)
    if row is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "编排不存在"})
    fields: dict[str, Any] = {}
    for field in ("name", "description", "enabled", "on_failure", "timeout_s"):
        if field in body:
            fields[field] = body[field]
    if "on_failure" in fields and fields["on_failure"] not in {"stop", "continue"}:
        raise HTTPException(
            status_code=400,
            detail={"code": "validation_error", "message": "on_failure 仅支持 stop / continue"},
        )
    if fields:
        await repo.update_workflow(workflow_id, **fields)
    if body.get("steps") is not None:
        steps = await _validate_steps(body["steps"], registry)
        await repo.replace_workflow_steps(workflow_id, steps)
    return {"ok": True}


@router.delete("/{workflow_id}")
async def delete_workflow(workflow_id: str) -> dict:
    row = await repo.get_workflow(workflow_id)
    if row is None:
        raise HTTPException(status_code=404, detail={"code": "not_found", "message": "编排不存在"})
    await repo.delete_workflow(workflow_id)
    return {"ok": True}


@router.post("/{workflow_id}/run")
async def run_workflow(workflow_id: str, request: Request, body: dict = {}) -> dict:
    orchestrator = getattr(request.app.state, "orchestrator", None)
    if orchestrator is None:
        raise HTTPException(status_code=503, detail={"code": "internal", "message": "编排服务未就绪"})
    input_data = body.get("input") if isinstance(body, dict) else None
    return await orchestrator.run(workflow_id, dict(input_data or {}))


@router.get("/{workflow_id}/runs")
async def list_workflow_runs(
    workflow_id: str,
    request: Request,
    status: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict:
    orchestrator = getattr(request.app.state, "orchestrator", None)
    runs = (
        await orchestrator.list_runs(
            workflow_id, limit=limit, offset=offset, status=status
        )
        if orchestrator
        else []
    )
    tasks = await repo.list_tasks_by_workflow(workflow_id)
    task_items = []
    for task in tasks:
        # P1：附上每步任务的输出，编排调试无需再逐条点进任务详情
        run = await repo.latest_run(task.id)
        output = json_loads(run.output_json, None) if run and run.output_json else None
        task_items.append(
            {
                "task_id": task.id,
                "step_seq": task.step_seq,
                "agent_id": task.agent_id,
                "status": task.status,
                "created_at": task.created_at,
                "finished_at": task.finished_at,
                "output": output if isinstance(output, dict) else None,
            }
        )
    # 只返回当前页 run 关联的步骤任务，避免历史增长后整体响应过大
    page_task_ids = {
        step.get("task_id")
        for run in runs
        for step in run.get("steps", [])
        if step.get("task_id")
    }
    if page_task_ids:
        task_items = [item for item in task_items if item["task_id"] in page_task_ids]
    total = await repo.count_workflow_runs(workflow_id, status=status)
    return {"items": runs, "tasks": task_items, "total": total, "limit": limit, "offset": offset}
