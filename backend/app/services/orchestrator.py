"""轻量编排执行器（P8 §7.2，不引入流程引擎）。

顺序遍历 workflow_steps：每步 = TaskService.create 一个普通任务（复用
tasks/runs/steps 记账）→ 轮询等待终态 → 取 run.output_json → 注入下一步。
支持：
- input_map 数据映射：{"field": "$.input.x" | "$.steps.0.output.y" | 字面量}
- condition 条件跳过：{"<jsonpath>": <期望值>}，全部相等才执行
- on_failure：stop（失败即停）| continue（跳过失败步继续）

P1：链状态落库到 workflow_runs，进程重启后仍可查询历史；启动时由
`repo.fail_stale_workflow_runs()` 把遗留 running 链标记为失败。
"""

from __future__ import annotations

import asyncio
import logging
import os
import socket
import time
import uuid
from datetime import datetime
from typing import Any

from app.api.errors import ApiError
from app.db import repo
from app.db.base import utcnow_iso
from app.db.repo import json_dumps, json_loads
from app.schemas.task import TaskCreateRequest
from app.services.python_step import PythonStepError, execute_python_step
from app.services.task import TERMINAL_STATUSES, TaskService

logger = logging.getLogger(__name__)

POLL_INTERVAL_S = 0.5
DEFAULT_STEP_TIMEOUT_S = 600


def _dig(obj: Any, parts: list[str]) -> Any:
    """按 . 分段路径取值；缺失返回 None。支持 dict key 与 list 下标。"""
    cur = obj
    for part in parts:
        if isinstance(cur, dict):
            if part not in cur:
                return None
            cur = cur[part]
        elif isinstance(cur, list):
            try:
                cur = cur[int(part)]
            except (ValueError, IndexError):
                return None
        else:
            return None
    return cur


def resolve_path(context: dict[str, Any], path: str) -> Any:
    """解析 $.input.* / $.steps.<seq>.output.* / $.prev.output.* 引用。"""
    if not isinstance(path, str) or not path.startswith("$"):
        return path  # 字面量
    parts = path.split(".")[1:]
    if not parts:
        return None
    root = parts[0]
    if root == "input":
        return _dig(context.get("input"), parts[1:])
    if root == "steps":
        if len(parts) < 2:
            return None
        step_state = context.get("steps", {}).get(parts[1])
        rest = parts[2:]
        if step_state is None:
            return None
        if rest and rest[0] == "output":
            return _dig(step_state.get("output"), rest[1:])
        return _dig(step_state, rest)
    if root == "prev":
        rest = parts[1:]
        if rest and rest[0] == "output":
            rest = rest[1:]
        return _dig(context.get("prev_output"), rest)
    return None


def build_step_input(context: dict[str, Any], input_map: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for field, ref in input_map.items():
        result[field] = resolve_path(context, ref) if isinstance(ref, str) else ref
    return result


def check_condition(context: dict[str, Any], condition: dict[str, Any]) -> bool:
    for path, expected in condition.items():
        if resolve_path(context, path) != expected:
            return False
    return True


def _epoch(value: str | None) -> float | None:
    """UTC ISO → epoch 秒（对外契约），无法解析返回 None。"""
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def serialize_run(row: Any) -> dict[str, Any]:
    """WorkflowRun ORM 行 → API 结构（时间统一为 epoch 秒）。"""
    return {
        "run_id": row.id,
        "workflow_id": row.workflow_id,
        "workflow_name": row.workflow_name,
        "status": row.status,
        "input": json_loads(row.input_json, {}),
        "steps": json_loads(row.steps_json, []),
        "error": row.error,
        "current_step_seq": getattr(row, "current_step_seq", 0),
        "attempt": getattr(row, "attempt", 1),
        "cancel_requested": bool(getattr(row, "cancel_requested", False)),
        "lease_owner": getattr(row, "lease_owner", None),
        "lease_expires_at": getattr(row, "lease_expires_at", None),
        "heartbeat_at": getattr(row, "heartbeat_at", None),
        "started_at": _epoch(row.started_at),
        "finished_at": _epoch(row.finished_at),
    }


class Orchestrator:
    """顺序编排执行。每步复用 TaskService → TaskQueue → Worker 全链路。"""

    def __init__(
        self, task_service: TaskService, *, poll_interval_s: float = POLL_INTERVAL_S
    ) -> None:
        self.task_service = task_service
        self.poll_interval_s = poll_interval_s
        # P1：运行中的编排协程与当前子任务，用于取消/诊断
        self._active: dict[str, asyncio.Task[Any]] = {}
        self._current_task: dict[str, str] = {}
        self._cancel_requested: set[str] = set()
        self._heartbeats: dict[str, asyncio.Task[Any]] = {}
        self._step_started: dict[tuple[str, int], float] = {}
        worker = getattr(task_service, "worker", None)
        self.worker_id = (
            f"orch:{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
        )
        self.lease_seconds = getattr(worker, "lease_seconds", 120.0)
        self.heartbeat_seconds = getattr(worker, "heartbeat_seconds", 20.0)

    # ---- API ----

    async def run(
        self,
        workflow_id: str,
        input_data: dict[str, Any],
        *,
        api_key_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        workflow = await repo.get_workflow(workflow_id)
        if workflow is None:
            raise ApiError("not_found", message="编排不存在")
        if not workflow.enabled:
            raise ApiError("validation_error", message="编排已停用")
        steps = await repo.list_workflow_steps(workflow_id)
        if not steps:
            raise ApiError("validation_error", message="编排没有步骤")

        try:
            run_row = await repo.create_workflow_run(
                workflow_id=workflow.id,
                workflow_name=workflow.name,
                input_data=input_data,
                api_key_id=api_key_id,
                idempotency_key=idempotency_key,
            )
        except Exception as exc:
            from sqlalchemy.exc import IntegrityError

            if not isinstance(exc, IntegrityError) or not api_key_id or not idempotency_key:
                raise
            existing = await repo.get_workflow_run_by_public_key(api_key_id, idempotency_key)
            if existing is None:
                raise
            if existing.workflow_id != workflow.id or json_loads(existing.input_json, {}) != input_data:
                raise ApiError("idempotency_conflict") from exc
            return {
                "run_id": existing.id,
                "workflow_id": existing.workflow_id,
                "status": existing.status,
                "replayed": True,
            }
        await self._start(
            run_row.id, workflow, steps, input_data, api_key_id=api_key_id
        )
        return {
            "run_id": run_row.id,
            "workflow_id": workflow.id,
            "status": "running",
            "step_count": len(steps),
        }

    async def _start(
        self,
        run_id: str,
        workflow: Any,
        steps: list[Any],
        input_data: dict[str, Any],
        *,
        initial_context: dict[str, Any] | None = None,
        prior_steps: list[dict[str, Any]] | None = None,
        start_seq: int | None = None,
        api_key_id: str | None = None,
    ) -> None:
        claimed = await repo.claim_workflow_run(
            run_id, self.worker_id, self.lease_seconds
        )
        if not claimed:
            logger.error(
                "orchestrator_claim_failed",
                extra={"event": "orchestrator_claim_failed", "run_id": run_id},
            )
            return
        heartbeat = asyncio.create_task(self._heartbeat_loop(run_id))
        self._heartbeats[run_id] = heartbeat
        task = asyncio.create_task(
            self._execute_chain(
                workflow,
                steps,
                input_data,
                run_id,
                initial_context=initial_context,
                prior_steps=prior_steps,
                start_seq=start_seq,
                api_key_id=api_key_id,
            )
        )
        self._active[run_id] = task

        def _cleanup(_t: asyncio.Task[Any]) -> None:
            self._active.pop(run_id, None)
            hb = self._heartbeats.pop(run_id, None)
            if hb is not None:
                hb.cancel()

        task.add_done_callback(_cleanup)

    async def _heartbeat_loop(self, run_id: str) -> None:
        while True:
            await asyncio.sleep(self.heartbeat_seconds)
            ok = await repo.heartbeat_workflow_run(
                run_id, self.worker_id, self.lease_seconds
            )
            if not ok:
                logger.warning(
                    "orchestrator_lease_lost",
                    extra={"event": "orchestrator_lease_lost", "run_id": run_id},
                )
                task = self._active.get(run_id)
                if task is not None and not task.done():
                    task.cancel()
                return

    async def cancel(self, run_id: str) -> dict[str, Any]:
        """取消编排：持久化取消意图、传播子任务，并终止当前编排协程。"""
        row = await repo.get_workflow_run(run_id)
        if row is None:
            raise ApiError("not_found", message="编排运行不存在")
        if row.status != "running":
            if row.status == "cancelled":
                return {"run_id": run_id, "status": "cancelled"}
            raise ApiError("validation_error", message="编排已结束，不能取消")
        self._cancel_requested.add(run_id)
        await repo.update_workflow_run(run_id, cancel_requested=True)

        # 即使当前实例没有编排协程，也从最近步骤记录找到仍在运行的子任务。
        current = self._current_task.get(run_id)
        if current is None:
            step_rows = await repo.list_step_runs(run_id)
            active = [item.task_id for item in step_rows if item.status == "running" and item.task_id]
            current = active[-1] if active else None
        if current:
            try:
                await self.task_service.cancel(current)
            except ApiError:
                pass
        task = self._active.get(run_id)
        if task is not None and not task.done():
            task.cancel()
        else:
            # 无主链：若没有活动子任务，可直接终态；有子任务则由 Worker 取消，
            # 编排链保持 cancelling 可诊断，不能假装所有子任务已停止。
            child_active = False
            for item in await repo.list_step_runs(run_id):
                if not item.task_id:
                    continue
                child = await repo.get_task(item.task_id)
                if child is not None and child.status in {"queued", "running"}:
                    child_active = True
                    break
            if not child_active:
                await repo.update_workflow_run(
                    run_id,
                    status="cancelled",
                    error="编排已取消",
                    finished_at=utcnow_iso(),
                    lease_owner=None,
                    lease_expires_at=None,
                    heartbeat_at=None,
                )
                await repo.update_step_run(
                    run_id,
                    row.current_step_seq,
                    status="cancelled",
                    error="编排已取消",
                    finished_at=utcnow_iso(),
                )
        return {"run_id": run_id, "status": "cancelling"}

    async def retry(self, run_id: str) -> dict[str, Any]:
        """从失败步骤重试：复用已完成步骤输出，创建新的 WorkflowRun。"""
        row = await repo.get_workflow_run(run_id)
        if row is None:
            raise ApiError("not_found", message="编排运行不存在")
        if row.status == "running":
            raise ApiError("validation_error", message="编排仍在运行，不能重试")
        workflow = await repo.get_workflow(row.workflow_id)
        if workflow is None:
            raise ApiError("not_found", message="编排定义已删除，无法重试")
        steps = await repo.list_workflow_steps(workflow.id)
        step_rows = await repo.list_step_runs(run_id)
        if step_rows:
            old_steps = [
                {
                    "seq": item.seq,
                    "step_type": item.step_type,
                    "agent_id": item.agent_id,
                    "status": item.status,
                    "task_id": item.task_id,
                    "output": json_loads(item.output_json, None) if item.output_json else None,
                }
                for item in step_rows
            ]
        else:
            old_steps = json_loads(row.steps_json, [])
        if not isinstance(old_steps, list) or not old_steps:
            raise ApiError("validation_error", message="没有可复用的步骤记录")

        context: dict[str, Any] = {
            "input": json_loads(row.input_json, {}),
            "steps": {},
            "prev_output": None,
        }
        prior: list[dict[str, Any]] = []
        start_seq: int | None = None
        for entry in sorted(old_steps, key=lambda item: int(item.get("seq", 0))):
            seq = int(entry.get("seq", 0))
            if entry.get("status") not in {"succeeded", "skipped"}:
                start_seq = seq
                break
            if entry.get("status") == "skipped":
                context["steps"][str(seq)] = {"output": {}, "status": "skipped", "task_id": None}
                prior.append(dict(entry))
                continue
            if (entry.get("step_type") or "agent") == "python":
                # 旧数据无 Python 输出时无法安全复用，从该步重跑
                output = entry.get("output")
                if output is None:
                    start_seq = seq
                    break
            task_id = entry.get("task_id")
            if (entry.get("step_type") or "agent") == "python":
                output = entry.get("output") or {}
            else:
                output = await self._task_output(str(task_id)) if task_id else None
            context["steps"][str(seq)] = {
                "output": output or {},
                "status": "succeeded",
                "task_id": task_id,
            }
            context["prev_output"] = output or {}
            prior.append(
                {
                    "seq": seq,
                    "step_type": entry.get("step_type") or "agent",
                    "agent_id": entry.get("agent_id") or "",
                    "status": "succeeded",
                    "task_id": task_id,
                }
            )
        if start_seq is None:
            raise ApiError("validation_error", message="没有失败步骤可重试")

        new_row = await repo.create_workflow_run(
            workflow_id=workflow.id,
            workflow_name=workflow.name,
            input_data=context["input"],
            api_key_id=getattr(row, "api_key_id", None),
        )
        await self._start(
            new_row.id,
            workflow,
            steps,
            context["input"],
            initial_context=context,
            prior_steps=prior,
            start_seq=start_seq,
            api_key_id=getattr(row, "api_key_id", None),
        )
        return {
            "run_id": new_row.id,
            "workflow_id": workflow.id,
            "status": "running",
            "retry_from_seq": start_seq,
        }

    async def get_run(self, run_token: str) -> dict[str, Any] | None:
        row = await repo.get_workflow_run(run_token)
        return serialize_run(row) if row else None

    async def diagnose_run(self, run_id: str) -> dict[str, Any] | None:
        """列出编排链与子 Task/Run 的状态不一致，供重启和告警定位。"""
        row = await repo.get_workflow_run(run_id)
        if row is None:
            return None
        issues: list[dict[str, Any]] = []
        steps = await repo.list_step_runs(run_id)
        for step in steps:
            if not step.task_id:
                continue
            task = await repo.get_task(step.task_id)
            run = await repo.latest_run(step.task_id)
            task_status = task.status if task else "missing"
            run_status = run.status if run else "missing"
            if step.status == "running" and task_status in {"completed", "failed", "cancelled"}:
                issues.append({
                    "code": "step_running_but_task_terminal",
                    "seq": step.seq,
                    "task_id": step.task_id,
                    "step_status": step.status,
                    "task_status": task_status,
                    "run_status": run_status,
                })
            elif step.status in {"succeeded", "failed", "cancelled"} and task_status not in {
                "completed", "failed", "cancelled", "missing"
            }:
                issues.append({
                    "code": "step_terminal_but_task_active",
                    "seq": step.seq,
                    "task_id": step.task_id,
                    "step_status": step.status,
                    "task_status": task_status,
                    "run_status": run_status,
                })
            elif task_status == "running" and run_status not in {"running", "created", "retrying"}:
                issues.append({
                    "code": "task_running_but_run_terminal",
                    "seq": step.seq,
                    "task_id": step.task_id,
                    "task_status": task_status,
                    "run_status": run_status,
                })
        if row.status == "running" and row.lease_expires_at:
            from app.db.base import utcnow_iso

            if row.lease_expires_at < utcnow_iso():
                issues.append({
                    "code": "workflow_lease_expired",
                    "current_step_seq": row.current_step_seq,
                    "lease_owner": row.lease_owner,
                    "lease_expires_at": row.lease_expires_at,
                })
        return {
            "run_id": run_id,
            "status": row.status,
            "current_step_seq": row.current_step_seq,
            "lease_owner": row.lease_owner,
            "issues": issues,
            "healthy": not issues,
        }

    async def list_runs(
        self,
        workflow_id: str | None = None,
        *,
        limit: int = 50,
        offset: int = 0,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        rows = await repo.list_workflow_runs(
            workflow_id, limit=limit, offset=offset, status=status
        )
        return [serialize_run(row) for row in rows]

    # ---- P9：重启恢复 ----

    async def recover_stale_runs(self) -> dict[str, int]:
        """启动时自动续链——租约过期但 status 仍为 running 的编排链复用 retry 的上下文重建逻辑从第一个未完成步续链。

        与 Worker 接管过期 Task 对称：Worker 接管 Task，Orchestrator 接管编排链。
        每条链独立 try/except，单条恢复失败不影响其他链。无法续链的链兜底标记为 failed，
        避免永久挂起。
        """
        orphan_rows = await repo.list_orphan_workflow_runs()
        recovered = 0
        failed = 0
        for row in orphan_rows:
            try:
                workflow = await repo.get_workflow(row.workflow_id)
                if workflow is None:
                    logger.warning(
                        "orchestrator_recover_skip_missing_workflow",
                        extra={"event": "orchestrator_recover_skip_missing_workflow",
                               "run_id": row.id, "workflow_id": row.workflow_id},
                    )
                    await repo.mark_workflow_run_failed(
                        row.id, "编排定义已删除，无法恢复"
                    )
                    failed += 1
                    continue
                steps = await repo.list_workflow_steps(workflow.id)
                if not steps:
                    await repo.mark_workflow_run_failed(
                        row.id, "编排没有步骤"
                    )
                    failed += 1
                    continue
                # 复用 retry() 的上下文重建逻辑
                step_rows = await repo.list_step_runs(row.id)
                old_steps = [
                    {
                        "seq": item.seq,
                        "step_type": item.step_type,
                        "agent_id": item.agent_id,
                        "status": item.status,
                        "task_id": item.task_id,
                        "output": json_loads(item.output_json, None) if item.output_json else None,
                    }
                    for item in step_rows
                ]

                context: dict[str, Any] = {
                    "input": json_loads(row.input_json, {}),
                    "steps": {},
                    "prev_output": None,
                }
                prior: list[dict[str, Any]] = []
                start_seq: int | None = None
                for entry in sorted(old_steps, key=lambda item: int(item.get("seq", 0))):
                    seq = int(entry.get("seq", 0))
                    if entry.get("status") not in {"succeeded", "skipped"}:
                        start_seq = seq
                        break
                    if entry.get("status") == "skipped":
                        context["steps"][str(seq)] = {"output": {}, "status": "skipped", "task_id": None}
                        prior.append(dict(entry))
                        continue
                    output = await self._task_output(str(entry.get("task_id"))) if entry.get("task_id") else None
                    context["steps"][str(seq)] = {
                        "output": output or {},
                        "status": "succeeded",
                        "task_id": entry.get("task_id"),
                    }
                    context["prev_output"] = output or {}
                    prior.append(dict(entry))

                if start_seq is None:
                    # 全部步骤已完成但链还挂在 running——理论上 _execute_chain 会写终态，
                    # 这种情况是链被 cancel 后子步骤全完成了。直接标 completed。
                    await repo.finish_workflow_run(
                        row.id, self.worker_id, "completed"
                    )
                    recovered += 1
                    continue

                await self._start(
                    row.id,
                    workflow,
                    steps,
                    context["input"],
                    initial_context=context,
                    prior_steps=prior,
                    start_seq=start_seq,
                    api_key_id=getattr(row, "api_key_id", None),
                )
                recovered += 1
                logger.info(
                    "orchestrator_run_recovered",
                    extra={
                        "event": "orchestrator_run_recovered",
                        "run_id": row.id,
                        "start_seq": start_seq,
                    },
                )
            except Exception as exc:  # noqa: BLE001
                logger.error(
                    "orchestrator_run_recover_failed",
                    extra={
                        "event": "orchestrator_run_recover_failed",
                        "run_id": row.id,
                        "error_type": type(exc).__name__,
                    },
                    exc_info=exc,
                )
                await repo.mark_workflow_run_failed(
                    row.id, f"启动恢复失败: {type(exc).__name__}"
                )
                failed += 1
        if recovered or failed:
            logger.info(
                "orchestrator_recover_done",
                extra={"event": "orchestrator_recover_done",
                       "recovered": recovered, "failed": failed},
            )
        return {"recovered": recovered, "failed": failed, "total": len(orphan_rows)}

    # ---- 执行 ----

    async def _execute_chain(
        self,
        workflow: Any,
        steps: list[Any],
        input_data: dict[str, Any],
        run_id: str,
        *,
        initial_context: dict[str, Any] | None = None,
        prior_steps: list[dict[str, Any]] | None = None,
        start_seq: int | None = None,
        api_key_id: str | None = None,
    ) -> None:
        context: dict[str, Any] = initial_context or {
            "input": input_data,
            "steps": {},
            "prev_output": None,
        }
        deadline = self._deadline(workflow.timeout_s)
        run_steps: list[dict[str, Any]] = list(prior_steps or [])
        final_status = "completed"
        error: str | None = None
        lease_lost = False

        try:
            for step in steps:
                if start_seq is not None and step.seq < start_seq:
                    continue
                if run_id in self._cancel_requested:
                    final_status = "cancelled"
                    error = "编排已取消"
                    break
                seq_key = str(step.seq)
                step_type = getattr(step, "step_type", "agent") or "agent"
                self._step_started[(run_id, step.seq)] = time.monotonic()
                await repo.create_step_run(
                    run_id,
                    step.seq,
                    step_type=step_type,
                    agent_id=step.agent_id or "",
                    task_id=None,
                    status="running",
                )
                if not await repo.heartbeat_workflow_run(
                    run_id, self.worker_id, self.lease_seconds, step_seq=step.seq
                ):
                    lease_lost = True
                    final_status = "failed"
                    error = "编排租约已失效，停止当前实例以避免重复执行"
                    break
                condition = json_loads(step.condition_json, None)
                if condition and not check_condition(context, condition):
                    run_steps.append(
                        {
                            "seq": step.seq,
                            "step_type": step_type,
                            "agent_id": step.agent_id,
                            "status": "skipped",
                            "task_id": None,
                        }
                    )
                    await repo.update_step_run(
                        run_id,
                        step.seq,
                        status="skipped",
                        finished_at=utcnow_iso(),
                        duration_ms=0,
                    )
                    await self._persist(run_id, steps=run_steps)
                    continue

                # Python 步骤：直接执行内联代码，不创建任务
                if step_type == "python":
                    entry = {
                        "seq": step.seq,
                        "step_type": "python",
                        "agent_id": "",
                        "status": "running",
                        "task_id": None,
                    }
                    run_steps.append(entry)
                    await self._persist(run_id, steps=run_steps)
                    try:
                        output = await execute_python_step(
                            step.code or "",
                            context,
                            timeout_s=min(
                                max(float(workflow.step_timeout_s or 30), 0.1),
                                float(workflow.timeout_s or DEFAULT_STEP_TIMEOUT_S),
                            )
                            if getattr(workflow, "step_timeout_s", None)
                            else min(30.0, max(float(workflow.timeout_s or 30), 0.1)),
                            max_output_bytes=1_000_000,
                        )
                    except PythonStepError as exc:
                        entry["status"] = "failed"
                        entry["error"] = str(exc)
                        await repo.update_step_run(
                            run_id,
                            step.seq,
                            status="failed",
                            error=str(exc),
                            finished_at=utcnow_iso(),
                            duration_ms=self._step_duration(run_id, step.seq),
                        )
                        context["steps"][seq_key] = {
                            "output": {},
                            "status": "failed",
                            "task_id": None,
                        }
                        if workflow.on_failure != "continue":
                            error = f"step {step.seq} (python) failed: {exc}"
                            final_status = "failed"
                            break
                        await self._persist(run_id, steps=run_steps)
                        continue
                    entry["status"] = "succeeded"
                    await repo.update_step_run(
                        run_id,
                        step.seq,
                        status="succeeded",
                        output_json=json_dumps(output),
                        finished_at=utcnow_iso(),
                        duration_ms=self._step_duration(run_id, step.seq),
                    )
                    context["steps"][seq_key] = {
                        "output": output,
                        "status": "succeeded",
                        "task_id": None,
                    }
                    context["prev_output"] = output
                    await self._persist(run_id, steps=run_steps)
                    continue

                base = await self._config_params(step.config_id)
                step_params = json_loads(step.params_json, {})
                input_map = json_loads(step.input_map_json, {}) or {}
                if input_map:
                    mapped = build_step_input(context, input_map)
                else:
                    # 未配置映射时：首步透传编排输入，后续步透传上一步输出
                    source = context.get("prev_output")
                    if source is None:
                        source = context.get("input")
                    mapped = dict(source) if isinstance(source, dict) else {}
                step_input = {**base, **(step_params if isinstance(step_params, dict) else {})}
                step_input.update({k: v for k, v in mapped.items() if v is not None})

                payload = TaskCreateRequest(
                    agent_id=step.agent_id,
                    input=step_input,
                    tier="background",
                    timeout_s=min(max(workflow.timeout_s, 1), DEFAULT_STEP_TIMEOUT_S * 3),
                )
                overrides = json_loads(step.model_overrides_json, None)
                summary, _ = await self.task_service.create(
                    payload,
                    workflow_id=workflow.id,
                    step_seq=step.seq,
                    model_overrides=overrides if isinstance(overrides, dict) else None,
                    api_key_id=api_key_id,
                )
                task_id = summary["task_id"]
                entry = {
                    "seq": step.seq,
                    "step_type": "agent",
                    "agent_id": step.agent_id,
                    "status": "running",
                    "task_id": task_id,
                }
                run_steps.append(entry)
                await repo.update_step_run(
                    run_id,
                    step.seq,
                    task_id=task_id,
                    input_json=json_dumps(step_input),
                )
                await self._persist(run_id, steps=run_steps)

                self._current_task[run_id] = task_id
                try:
                    final = await self._wait_task(task_id, deadline, run_id=run_id)
                finally:
                    self._current_task.pop(run_id, None)
                if run_id in self._cancel_requested:
                    final = "cancelled"
                output = await self._task_output(task_id) if final == "completed" else None
                context["steps"][seq_key] = {
                    "output": output or {},
                    "status": final,
                    "task_id": task_id,
                }
                if final == "completed":
                    context["prev_output"] = output or {}
                    entry["status"] = "succeeded"
                else:
                    entry["status"] = final
                await repo.update_step_run(
                    run_id,
                    step.seq,
                    status="succeeded" if final == "completed" else final,
                    output_json=json_dumps(output) if output is not None else None,
                    error=f"step {step.seq} {final}" if final != "completed" else None,
                    finished_at=utcnow_iso(),
                    duration_ms=self._step_duration(run_id, step.seq),
                )
                if final != "completed" and (
                    final == "cancelled" or workflow.on_failure != "continue"
                ):
                    error = f"step {step.seq} ({step.agent_id}) {final}"
                    final_status = "cancelled" if final == "cancelled" else "failed"
                    break
                await self._persist(run_id, steps=run_steps)
        except asyncio.CancelledError:
            # 进程重启 / 主动取消：必须标记终态，不能让 finally 误写 completed
            final_status = "cancelled" if run_id in self._cancel_requested else "failed"
            error = "编排已取消" if final_status == "cancelled" else "编排执行被中断（服务重启）"
            raise
        except ApiError as exc:
            error = str(exc.message)
            final_status = "failed"
        except Exception as exc:  # noqa: BLE001
            logger.error(
                "orchestrator_chain_error",
                extra={"event": "orchestrator_chain_error", "workflow_id": workflow.id},
                exc_info=exc,
            )
            error = type(exc).__name__
            final_status = "failed"
        finally:
            if not lease_lost:
                await self._persist(run_id, steps=run_steps)
            finished_ok = await repo.finish_workflow_run(
                run_id, self.worker_id, final_status, error=error
            )
            if not finished_ok:
                logger.warning(
                    "orchestrator_finish_skipped",
                    extra={
                        "event": "orchestrator_finish_skipped",
                        "run_id": run_id,
                        "status": final_status,
                    },
                )

    @staticmethod
    def _deadline(timeout_s: int) -> float:
        return time.time() + max(timeout_s, 1)

    def _step_duration(self, run_id: str, seq: int) -> int:
        started = self._step_started.pop((run_id, seq), None)
        if started is None:
            return 0
        return int((time.monotonic() - started) * 1000)

    async def _persist(
        self,
        run_id: str,
        *,
        status: str | None = None,
        steps: list[dict[str, Any]] | None = None,
        error: str | None = None,
        finished: bool = False,
    ) -> None:
        fields: dict[str, Any] = {}
        if status is not None:
            fields["status"] = status
        if steps is not None:
            fields["steps_json"] = json_dumps(steps)
        if error is not None:
            fields["error"] = error
        if finished:
            fields["finished_at"] = utcnow_iso()
        if fields:
            await repo.update_workflow_run(run_id, **fields)

    async def _config_params(self, config_id: str | None) -> dict[str, Any]:
        if not config_id:
            return {}
        config = await repo.get_agent_config(config_id)
        if config is None:
            raise ApiError("not_found", message=f"编排步骤引用的配置不存在: {config_id}")
        params = json_loads(config.params_json, {})
        if not params:
            params = json_loads(config.defaults_json, {})
        return params if isinstance(params, dict) else {}

    async def _wait_task(
        self, task_id: str, deadline: float, *, run_id: str | None = None
    ) -> str:
        """轮询直到任务进入终态；超时返回 timeout。"""
        while time.time() < deadline:
            if run_id and run_id in self._cancel_requested:
                try:
                    await self.task_service.cancel(task_id)
                except ApiError:
                    pass
                return "cancelled"
            task = await repo.get_task(task_id)
            if task is None:
                return "failed"
            if task.status in TERMINAL_STATUSES:
                return task.status
            await asyncio.sleep(self.poll_interval_s)
        # 超时：尝试取消，避免僵尸步骤
        try:
            await self.task_service.cancel(task_id)
        except ApiError:
            pass
        return "timeout"

    async def _task_output(self, task_id: str) -> dict[str, Any] | None:
        run = await repo.latest_run(task_id)
        if run is None or not run.output_json:
            return None
        output = json_loads(run.output_json, None)
        return output if isinstance(output, dict) else None
