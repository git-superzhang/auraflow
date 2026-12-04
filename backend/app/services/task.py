"""异步任务编排服务（docs/04-接口/API.md §6、docs/03-模块/任务运行时.md）。"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from app.api.errors import ApiError
from app.config import get_config
from app.db import repo
from app.db.repo import json_loads
from app.domain.agents.registry import AgentRegistry, UnknownAgentError
from app.domain.runtime.scheduler import Scheduler
from app.domain.runtime.task_queue import TaskQueue
from app.domain.runtime.worker import Worker
from app.infra.checkpoint_store import DbCheckpointStore
from app.schemas.task import TaskCreateRequest

logger = logging.getLogger(__name__)

TERMINAL_STATUSES = {"completed", "failed", "cancelled"}


class TaskService:
    """Task 创建、查询、取消与恢复。"""

    def __init__(
        self,
        *,
        queue: TaskQueue,
        scheduler: Scheduler,
        registry: AgentRegistry,
        worker: Worker,
        checkpoint_store: DbCheckpointStore | None = None,
    ) -> None:
        self.queue = queue
        self.scheduler = scheduler
        self.registry = registry
        self.worker = worker
        self.checkpoints = checkpoint_store or DbCheckpointStore()
        cfg = get_config()
        self.max_attempts = cfg.get_int("task.retry.max", 3) + 1

    async def create(
        self,
        payload: TaskCreateRequest,
        *,
        idempotency_key: str | None = None,
        workflow_id: str | None = None,
        step_seq: int | None = None,
        model_overrides: dict[str, Any] | None = None,
        source: str | None = None,
        schedule_id: str | None = None,
        api_key_id: str | None = None,
        idempotency_scope: str = "default",
    ) -> tuple[dict[str, Any], bool]:
        """创建并入队；返回 (task 摘要, 是否新建)。"""
        if not payload.agent_id:
            raise ApiError("validation_error", message="单任务创建必须提供 agent_id")
        try:
            self.registry.get_spec(payload.agent_id)
        except UnknownAgentError as exc:
            raise ApiError("not_found", message=f"Agent 不存在: {payload.agent_id}") from exc

        input_data = dict(payload.input)
        agent_config_id: str | None = None
        effective_tier = payload.tier
        effective_timeout_s = payload.timeout_s
        effective_priority: int | None = None
        effective_model_overrides: dict[str, Any] | None = (
            dict(model_overrides) if model_overrides else None
        )
        if payload.config_id:
            config = await repo.get_agent_config(payload.config_id)
            if config is None:
                raise ApiError("not_found", message=f"配置实例不存在: {payload.config_id}")
            if config.agent_id != payload.agent_id:
                raise ApiError(
                    "validation_error",
                    message=f"配置 {payload.config_id} 不属于 Agent {payload.agent_id}",
                )
            agent_config_id = config.id
            base = json_loads(config.params_json, {})
            if not base:
                base = json_loads(config.defaults_json, {})
            if isinstance(base, dict):
                # 显式 input 覆盖配置默认值
                input_data = {**base, **input_data}
            # P9：配置级调度参数——显式传入优先级最高，config 作为默认值兜底
            # tier：payload 仍为默认 background 时才让 config.tier 有覆盖机会，
            # 但 config.tier=scheduled 而 payload.scheduled_at 为空时退化为 background
            if payload.tier == "background":
                if config.tier == "scheduled" and not payload.scheduled_at:
                    effective_tier = "background"
                else:
                    effective_tier = config.tier
            # timeout_s：payload 仍为默认 600 时用 config.timeout_s
            if payload.timeout_s == 600:
                effective_timeout_s = config.timeout_s
            # priority：payload 无此字段，直接用 config
            effective_priority = config.priority
            # model_overrides：config 为底，显式传入覆盖
            cfg_overrides = json_loads(config.model_overrides_json, None)
            if isinstance(cfg_overrides, dict) and cfg_overrides:
                if effective_model_overrides is None:
                    effective_model_overrides = dict(cfg_overrides)
                else:
                    effective_model_overrides = {**cfg_overrides, **effective_model_overrides}

        key = idempotency_key or repo.new_id()
        # P9：request_hash 必须用合并后的 effective_* 字段，否则幂等判断会错判
        request_hash = hashlib.sha256(
            json.dumps(
                {
                    "agent_id": payload.agent_id,
                    "tier": effective_tier,
                    "input": input_data,
                    "timeout_s": effective_timeout_s,
                    "scheduled_at": payload.scheduled_at,
                    "priority": effective_priority,
                    "model_overrides": effective_model_overrides,
                },
                ensure_ascii=False,
                sort_keys=True,
            ).encode("utf-8")
        ).hexdigest()

        def same_request(existing: Any) -> bool:
            if existing.request_hash:
                return existing.request_hash == request_hash
            # 兼容迁移前没有 request_hash 的历史幂等记录。
            return (
                existing.agent_id == payload.agent_id
                and existing.tier == effective_tier
                and existing.timeout_s == effective_timeout_s
                and existing.scheduled_at == payload.scheduled_at
                and json_loads(existing.input, {}) == input_data
            )

        if idempotency_key:
            scoped_key = f"{idempotency_scope}:{idempotency_key}" if idempotency_scope != "default" else idempotency_key
            existing = await repo.get_task_by_idempotency(scoped_key)
            if existing is not None:
                if not same_request(existing):
                    raise ApiError("idempotency_conflict")
                return self._summary(existing), False

        # P9：scheduled 判断也必须用 effective_tier（config 可能覆盖了 tier）
        scheduled = effective_tier == "scheduled" and bool(payload.scheduled_at)
        if payload.scheduled_at and effective_tier != "scheduled":
            raise ApiError(
                "validation_error",
                message="指定 scheduled_at 时 tier 必须为 scheduled",
            )
        run_at: datetime | None = None
        if scheduled:
            run_at = self._parse_time(payload.scheduled_at)  # 先校验格式
            if run_at <= datetime.now(timezone.utc):
                raise ApiError(
                    "validation_error", message="scheduled_at 必须晚于当前时间"
                )

        from sqlalchemy.exc import IntegrityError

        try:
            task = await repo.create_task(
                idempotency_key=scoped_key if idempotency_key else key,
                task_type=payload.agent_id,
                agent_id=payload.agent_id,
                input_data=input_data,
                tier=effective_tier,
                status="scheduled" if scheduled else "queued",
                priority=effective_priority if effective_priority is not None else 0,
                timeout_s=effective_timeout_s,
                scheduled_at=payload.scheduled_at,
                workflow_id=workflow_id,
                step_seq=step_seq,
                model_overrides=effective_model_overrides,
                source=source,
                schedule_id=schedule_id,
                agent_config_id=agent_config_id,
                available_at=payload.scheduled_at if scheduled else repo.utcnow_iso(),
                max_attempts=self.max_attempts,
                idempotency_scope=idempotency_scope,
                request_hash=request_hash,
                api_key_id=api_key_id,
            )
        except IntegrityError:
            if not idempotency_key:
                raise
            existing = await repo.get_task_by_idempotency(scoped_key)
            if existing is None:
                raise
            if not same_request(existing):
                raise ApiError("idempotency_conflict")
            return self._summary(existing), False

        if scheduled and run_at is not None:
            self._schedule(task.id, run_at)
        else:
            await self.queue.enqueue(task.id, task.tier, task.priority)

        return self._summary(task), True

    def _schedule(self, task_id: str, run_at: datetime) -> None:
        async def activate() -> None:
            await self.activate_scheduled(task_id)

        self.scheduler.add_job(
            task_id,
            activate,
            {"type": "date", "run_date": run_at},
            tier="scheduled",
        )

    async def activate_scheduled(self, task_id: str) -> None:
        """定时到点：条件更新 scheduled → queued 后入队，避免取消后被重新拉起。"""
        activated = await repo.activate_scheduled_task(task_id)
        if not activated:
            return
        task = await repo.get_task(task_id)
        if task is not None:
            await self.queue.enqueue(task.id, task.tier, task.priority)

    async def restore_scheduled(self) -> int:
        """启动时恢复 DB 中的定时任务；过期任务立即入队，未到期重新注册 job。"""
        restored = 0
        for task in await repo.list_tasks_by_status("scheduled"):
            if not task.scheduled_at:
                await repo.update_task(task.id, status="queued")
                await self.queue.enqueue(task.id, task.tier, task.priority)
                restored += 1
                continue
            try:
                run_at = self._parse_time(task.scheduled_at)
            except ApiError:
                await repo.update_task(
                    task.id,
                    status="failed",
                    finished_at=repo.utcnow_iso(),
                )
                continue
            if run_at <= datetime.now(timezone.utc):
                await self.activate_scheduled(task.id)
            else:
                self._schedule(task.id, run_at)
            restored += 1
        if restored:
            logger.info(
                "scheduled_tasks_restored",
                extra={"event": "scheduled_tasks_restored", "count": restored},
            )
        return restored

    @staticmethod
    def _parse_time(value: str) -> datetime:
        text = value.strip().replace("Z", "+00:00")
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError as exc:
            raise ApiError(
                "validation_error", message="scheduled_at 不是合法 ISO8601 时间"
            ) from exc
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=ZoneInfo("Asia/Shanghai"))
        return parsed.astimezone(timezone.utc)

    # ---- 查询 ----

    async def list(
        self,
        *,
        status: str | None = None,
        agent_id: str | None = None,
        tier: str | None = None,
        schedule_id: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> dict[str, Any]:
        rows, total = await repo.list_tasks(
            status=status,
            agent_id=agent_id,
            tier=tier,
            schedule_id=schedule_id,
            limit=limit,
            offset=offset,
        )
        return {
            "items": [self._summary(row) for row in rows],
            "total": total,
            "limit": limit,
            "offset": offset,
        }

    async def detail(self, task_id: str) -> dict[str, Any]:
        task = await repo.get_task(task_id)
        if task is None:
            raise ApiError("not_found", message="任务不存在")
        runs = await repo.list_runs_for_task(task_id)
        latest = runs[-1] if runs else None
        resumable = False
        if (
            latest is not None
            and task.status in TERMINAL_STATUSES
            and latest.status not in {"created", "running", "retrying"}
            and latest.status != "succeeded"
        ):
            resumable = (await self.checkpoints.load(latest.id)) is not None
        run_items = []
        for run in runs:
            steps = await repo.list_steps(run.id)
            run_items.append(
                {
                    "run_id": run.id,
                    "seq": run.seq,
                    "status": run.status,
                    "agent_version": run.agent_version,
                    "model_profile": run.model_profile,
                    "error_type": run.error_type,
                    "retry_count": run.retry_count,
                    "started_at": run.started_at,
                    "finished_at": run.finished_at,
                    # P1：编排 / 调试需要看到 Agent 输出
                    "output": json_loads(run.output_json, None),
                    "steps": [
                        {
                            "step_id": step.id,
                            "name": step.name,
                            "order": step.order,
                            "status": step.status,
                            "duration_ms": step.duration_ms,
                        }
                        for step in steps
                    ],
                }
            )
        return {
            "task_id": task.id,
            "idempotency_key": task.idempotency_key,
            "type": task.type,
            "agent_id": task.agent_id,
            "tier": task.tier,
            "status": task.status,
            "input": json_loads(task.input, {}),
            "priority": task.priority,
            "timeout_s": task.timeout_s,
            # P1：定时与恢复元数据
            "scheduled_at": task.scheduled_at,
            "available_at": task.scheduled_at,
            "attempt": latest.seq if latest is not None else 0,
            "resumable": resumable,
            "config_id": getattr(task, "agent_config_id", None),
            # P2：租约/心跳诊断
            "runtime_attempt": getattr(task, "attempt", 0),
            "max_attempts": getattr(task, "max_attempts", 0),
            "lease_owner": getattr(task, "lease_owner", None),
            "lease_expires_at": getattr(task, "lease_expires_at", None),
            "heartbeat_at": getattr(task, "heartbeat_at", None),
            "cancel_requested": bool(getattr(task, "cancel_requested", False)),
            "last_error": getattr(task, "last_error", None),
            "progress": json_loads(getattr(task, "progress_json", None), None),
            "available_at": getattr(task, "available_at", None),
            # P1：编排来源（单 Agent 任务为 null）
            "workflow_id": task.workflow_id,
            "step_seq": task.step_seq,
            "created_at": task.created_at,
            "started_at": task.started_at,
            "finished_at": task.finished_at,
            "runs": run_items,
        }

    async def latest_run_id(self, task_id: str) -> str | None:
        run = await repo.latest_run(task_id)
        return run.id if run else None

    # ---- 取消 / 恢复 ----

    async def cancel(self, task_id: str) -> dict[str, str]:
        task = await repo.get_task(task_id)
        if task is None:
            raise ApiError("not_found", message="任务不存在")
        if task.status in TERMINAL_STATUSES:
            raise ApiError("task_not_cancellable")

        if task.status in {"queued", "scheduled"}:
            if task.status == "scheduled" or task.tier == "scheduled":
                self.scheduler.remove_job(task.id)
            # P8：同步摘除内存队列条目，保证队列快照一致
            await self.queue.remove(task.id)
            cancelled = await repo.request_task_cancel(task.id)
            if not cancelled:
                current = await repo.get_task(task.id)
                if current is None or current.status in TERMINAL_STATUSES:
                    raise ApiError("task_not_cancellable")
            return {"task_id": task.id, "status": "cancelled"}

        run = await repo.latest_run(task.id)
        if run is not None:
            # P2：先写取消意图，再由租约持有者完成终态迁移，避免取消/成功竞争。
            # 条件更新若发现任务已在读取后结束，应返回 409，而不是谎报 cancelling。
            if not await repo.request_task_cancel(task.id):
                raise ApiError("task_not_cancellable")
            await repo.request_run_cancel(run.id)
            await self.worker.cancel(run.id)
            current = await repo.get_task(task.id)
            status = "cancelled" if current is not None and current.status == "cancelled" else "cancelling"
            return {"task_id": task.id, "status": status}
        if not await repo.request_task_cancel(task.id):
            raise ApiError("task_not_cancellable")
        return {"task_id": task.id, "status": "cancelled"}

    async def resume_run(self, task_id: str, run_id: str) -> dict[str, str]:
        task = await repo.get_task(task_id)
        if task is None:
            raise ApiError("not_found", message="任务不存在")
        run = await repo.get_run(run_id)
        if run is None or run.task_id != task_id:
            raise ApiError("not_found", message="Run 不存在")
        checkpoint = await self.checkpoints.load(run_id)
        if checkpoint is None:
            raise ApiError("run_not_resumable")
        if task.status not in TERMINAL_STATUSES:
            raise ApiError("run_not_resumable", message="任务仍在执行，不能重复恢复")
        latest = await repo.latest_run(task_id)
        if latest is not None and latest.status in {"created", "running", "retrying"}:
            raise ApiError("run_not_resumable", message="任务已有活动 Run")

        new_run = await repo.create_run(
            task_id=task.id,
            agent_id=run.agent_id,
            agent_version=run.agent_version,
            model_profile=run.model_profile,
            input_data=json_loads(task.input, {}),
            timeout_s=task.timeout_s,
            model_overrides=json_loads(run.model_overrides_json, None),
        )
        await repo.update_task(
            task.id,
            status="queued",
            available_at=repo.utcnow_iso(),
            cancel_requested=False,
            finished_at=None,
        )
        await self.queue.enqueue(task.id, task.tier, task.priority)
        return {"run_id": new_run.id, "status": "created"}

    # ---- P8：队列可视化 / 插队 / 优先级调整 ----

    def queue_snapshot(self) -> list[dict[str, Any]]:
        """内存队列有序快照（出队优先级从先到后）。"""
        return self.queue.snapshot()

    async def jump(self, task_id: str) -> dict[str, Any]:
        """插队：排队中任务提升到同 tier 队首；定时任务仅调整落库优先级。"""
        task = await repo.get_task(task_id)
        if task is None:
            raise ApiError("not_found", message="任务不存在")
        if task.status != "queued":
            raise ApiError("validation_error", message="仅排队中的任务可插队")

        new_priority = await self.queue.jump(task.id)
        if new_priority is None:
            # 定时任务尚未入队：仅调整 DB 优先级，触发入队时生效
            if task.tier != "scheduled":
                raise ApiError("validation_error", message="任务不在队列中")
            new_priority = task.priority - 1
        await repo.update_task(task.id, priority=new_priority)
        return {"task_id": task.id, "priority": new_priority, "moved": new_priority != task.priority}

    async def update_priority(self, task_id: str, priority: int) -> dict[str, Any]:
        """调整优先级并重排队列（仅排队中任务可重排）。"""
        task = await repo.get_task(task_id)
        if task is None:
            raise ApiError("not_found", message="任务不存在")
        await repo.update_task(task.id, priority=priority)
        requeued = False
        if task.status == "queued":
            removed = await self.queue.remove(task.id)
            if removed:
                await self.queue.enqueue(task.id, task.tier, priority)
                requeued = True
        return {"task_id": task.id, "priority": priority, "requeued": requeued}

    async def delete(self, task_id: str) -> dict[str, Any]:
        """删除终态任务及其全部关联数据（Run/步骤/产物/断点/事件/批处理台账）。

        仅允许删除终态任务（completed/failed/cancelled）；排队中/运行中返回 409，
        避免 Worker 正在写入时数据被删除。
        """
        task = await repo.get_task(task_id)
        if task is None:
            raise ApiError("not_found", message="任务不存在")
        if task.status not in TERMINAL_STATUSES:
            raise ApiError("task_not_deletable")

        result = await repo.delete_task(task_id)
        removed = 0
        for raw_path in result["artifact_paths"]:
            path = Path(raw_path)
            try:
                if path.is_file():
                    path.unlink()
                    removed += 1
                # 产物目录结构为 artifacts/<run_id[:2]>/<run_id>/，空目录一并回收
                parent = path.parent
                for _ in range(2):
                    if parent.is_dir() and not any(parent.iterdir()):
                        parent.rmdir()
                    parent = parent.parent
            except OSError as exc:
                logger.warning(
                    "task_artifact_cleanup_failed",
                    extra={
                        "event": "task_artifact_cleanup_failed",
                        "task_id": task_id,
                        "path": raw_path,
                        "error_type": type(exc).__name__,
                    },
                )
        return {
            "task_id": task_id,
            "deleted": True,
            "runs": len(result["run_ids"]),
            "artifacts": removed,
        }

    # ---- P1：批处理失败项重试 ----

    async def retry_batch_items(
        self, task_id: str, *, item_key: str | None = None
    ) -> dict[str, Any]:
        """把 failed 批次条目重置为 pending，并让任务重新入队执行剩余项。"""
        task = await repo.get_task(task_id)
        if task is None:
            raise ApiError("not_found", message="任务不存在")
        if task.status not in TERMINAL_STATUSES:
            raise ApiError("validation_error", message="任务仍在执行，不能重试批次条目")
        reset = await repo.reset_batch_items(task_id, item_key)
        if reset == 0:
            raise ApiError("validation_error", message="没有可重试的失败条目")
        if not await repo.requeue_terminal_task(task_id):
            raise ApiError("validation_error", message="任务状态已变化，未能重新入队")
        await self.queue.enqueue(task.id, task.tier, task.priority)
        return {"task_id": task.id, "reset": reset, "status": "queued"}

    # ---- 序列化 ----

    @staticmethod
    def _summary(task: Any) -> dict[str, Any]:
        return {
            "task_id": task.id,
            "type": task.type,
            "agent_id": task.agent_id,
            "tier": task.tier,
            "status": task.status,
            "priority": task.priority,
            "scheduled_at": task.scheduled_at,
            "available_at": task.scheduled_at,
            "created_at": task.created_at,
            "started_at": task.started_at,
            "finished_at": task.finished_at,
            "progress": json_loads(getattr(task, "progress_json", None), None),
        }
