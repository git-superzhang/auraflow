"""Schedule 周期调度服务（P1-3, P10）。

DB 是调度真相源，APScheduler 只负责按 cron 触发；next_run_at 由 DB 记录。
P10 补齐：调度目标可以是单 Agent 也可以是编排链（workflow_id），
overlap skip 按目标类型分别查 Task / WorkflowRun 的运行状态。
默认错过窗口不补跑，上一运行未结束按 overlap_policy 跳过或排队。
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

from apscheduler.triggers.cron import CronTrigger

from app.api.errors import ApiError
from app.db import repo
from app.db.repo import json_loads
from app.db.repo_tasks import is_workflow_run_running
from app.domain.runtime.scheduler import Scheduler
from app.schemas.task import TaskCreateRequest
from app.services.orchestrator import Orchestrator
from app.services.task import TaskService

logger = logging.getLogger(__name__)

TERMINAL = {"completed", "failed", "cancelled"}


def _serialize(row: Any, scheduler: Scheduler) -> dict[str, Any]:
    next_run = row.next_run_at
    if row.status == "active":
        job_id = f"schedule:{row.id}"
        next_run = scheduler.next_run_at(job_id) or next_run
    target_type = "workflow" if row.workflow_id else "agent"
    return {
        "id": row.id,
        "target_type": target_type,
        "agent_id": row.agent_id,
        "workflow_id": row.workflow_id,
        "config_key": row.config_key,
        "cron": row.cron,
        "timezone": row.timezone,
        "overlap_policy": row.overlap_policy,
        "enabled": row.status == "active",
        "status": row.status,
        # 注：tier/priority/timeout_s 只对 agent 计划生效
        "tier": row.tier,
        "priority": row.priority,
        "timeout_s": row.timeout_s,
        "input": json_loads(row.input_json, {}),
        "window_start": row.window_start,
        "window_end": row.window_end,
        "next_run_at": next_run,
        "last_run_at": row.last_run_at,
        "last_run_id": row.last_run_id,
        "last_run_type": row.last_run_type,
        "last_task_id": row.last_task_id,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


class ScheduleService:
    def __init__(
        self,
        task_service: TaskService,
        scheduler: Scheduler,
        orchestrator: Orchestrator | None = None,
    ) -> None:
        self.task_service = task_service
        self.scheduler = scheduler
        self.orchestrator = orchestrator

    # ---- 生命周期 ----

    async def load_active(self) -> int:
        """启动时从 DB 加载启用计划；错过窗口不补跑，只重算下次运行。"""
        loaded = 0
        for row in await repo.list_schedules():
            if row.status != "active":
                continue
            try:
                self._register(row)
                loaded += 1
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "schedule_register_failed",
                    extra={"event": "schedule_register_failed", "schedule_id": row.id},
                    exc_info=exc,
                )
        return loaded

    def _register(self, row: Any) -> None:
        import functools

        self.scheduler.add_cron_job(
            f"schedule:{row.id}",
            functools.partial(self.fire, row.id),
            row.cron,
            timezone=row.timezone or "Asia/Shanghai",
        )

    def _unregister(self, schedule_id: str) -> None:
        self.scheduler.remove_job(f"schedule:{schedule_id}")

    @staticmethod
    def _validate_cron(cron: str, timezone_name: str) -> None:
        try:
            CronTrigger.from_crontab(cron, timezone=timezone_name)
        except Exception as exc:  # noqa: BLE001
            raise ApiError("validation_error", message=f"cron 表达式非法: {exc}") from exc

    @staticmethod
    def _next_fire(cron: str, timezone_name: str) -> str | None:
        try:
            trigger = CronTrigger.from_crontab(cron, timezone=timezone_name)
            now = datetime.now(ZoneInfo(timezone_name))
            nxt = trigger.get_next_fire_time(None, now)
            return nxt.astimezone(timezone.utc).isoformat() if nxt else None
        except Exception:  # noqa: BLE001
            return None

    @staticmethod
    def _resolve_target(body: dict[str, Any]) -> tuple[str | None, str | None]:
        """从 body 提取 agent_id / workflow_id 并做互斥校验；返回 (agent_id, workflow_id)。"""
        agent_id = body.get("agent_id")
        workflow_id = body.get("workflow_id")
        if agent_id and workflow_id:
            raise ApiError("validation_error", message="agent_id 与 workflow_id 互斥，只能提供其一")
        if not agent_id and not workflow_id:
            raise ApiError("validation_error", message="agent_id 与 workflow_id 至少提供一个")
        return (str(agent_id).strip() if agent_id else None, str(workflow_id).strip() if workflow_id else None)

    # ---- CRUD ----

    async def list(self) -> dict[str, Any]:
        rows = await repo.list_schedules()
        return {"items": [_serialize(row, self.scheduler) for row in rows]}

    async def get(self, schedule_id: str) -> dict[str, Any]:
        row = await repo.get_schedule(schedule_id)
        if row is None:
            raise ApiError("not_found", message="调度计划不存在")
        return _serialize(row, self.scheduler)

    async def create(self, body: dict[str, Any]) -> dict[str, Any]:
        agent_id, workflow_id = self._resolve_target(body)
        cron = str(body.get("cron") or "").strip()
        if not cron:
            raise ApiError("validation_error", message="cron 必填")

        if agent_id:
            try:
                self.task_service.registry.get_spec(agent_id)
            except Exception as exc:  # noqa: BLE001
                raise ApiError("not_found", message=f"Agent 不存在: {agent_id}") from exc
        elif workflow_id:
            workflow = await repo.get_workflow(workflow_id)
            if workflow is None or not workflow.enabled:
                raise ApiError("not_found", message=f"编排不存在或已停用: {workflow_id}")
            steps = await repo.list_workflow_steps(workflow_id)
            if not steps:
                raise ApiError("validation_error", message=f"编排 {workflow_id} 没有步骤")

        timezone_name = str(body.get("timezone") or "Asia/Shanghai")
        self._validate_cron(cron, timezone_name)
        overlap = str(body.get("overlap_policy") or "skip")
        if overlap not in {"skip", "queue"}:
            raise ApiError("validation_error", message="overlap_policy 仅支持 skip / queue")

        config_key = body.get("config_key")
        if config_key:
            if not agent_id:
                raise ApiError("validation_error", message="config_key 仅适用于 Agent 计划")
            config = await repo.get_agent_config_by_key(str(config_key)) or await repo.get_agent_config(
                str(config_key)
            )
            if config is None or config.agent_id != agent_id:
                raise ApiError("validation_error", message="配置实例不存在或不属于该 Agent")
            config_key = config.key

        tier = str(body.get("tier") or "background")
        # tier/priority/timeout_s/config_key 只对 agent 计划生效，但不拒绝 workflow 计划传入
        row = await repo.create_schedule(
            agent_id=agent_id,
            workflow_id=workflow_id,
            config_key=config_key,
            cron=cron,
            timezone=timezone_name,
            overlap_policy=overlap,
            tier=tier if agent_id else "scheduled",
            priority=int(body.get("priority") or 0),
            timeout_s=int(body.get("timeout_s") or 600),
            input_data=body.get("input") if isinstance(body.get("input"), dict) else {},
            status="active" if body.get("enabled", True) else "paused",
            source=str(body.get("source") or "manual"),
            next_run_at=self._next_fire(cron, timezone_name),
        )
        if row.status == "active":
            self._register(row)
            await repo.update_schedule(row.id, next_run_at=self._next_fire(cron, timezone_name))
        return await self.get(row.id)

    async def update(self, schedule_id: str, body: dict[str, Any]) -> dict[str, Any]:
        row = await repo.get_schedule(schedule_id)
        if row is None:
            raise ApiError("not_found", message="调度计划不存在")

        fields: dict[str, Any] = {}
        if "cron" in body:
            cron = str(body["cron"]).strip()
            timezone_name = str(body.get("timezone") or row.timezone or "Asia/Shanghai")
            self._validate_cron(cron, timezone_name)
            fields["cron"] = cron
        if "timezone" in body:
            fields["timezone"] = str(body["timezone"] or "Asia/Shanghai")
        if "overlap_policy" in body:
            overlap = str(body["overlap_policy"])
            if overlap not in {"skip", "queue"}:
                raise ApiError("validation_error", message="overlap_policy 仅支持 skip / queue")
            fields["overlap_policy"] = overlap

        # 目标切换：agent_id ↔ workflow_id
        new_agent_id = body.get("agent_id")
        new_workflow_id = body.get("workflow_id")
        if new_agent_id or new_workflow_id:
            a_id, w_id = self._resolve_target(body)
            if a_id:
                try:
                    self.task_service.registry.get_spec(a_id)
                except Exception as exc:  # noqa: BLE001
                    raise ApiError("not_found", message=f"Agent 不存在: {a_id}") from exc
                fields["agent_id"] = a_id
                fields["workflow_id"] = None
                fields["config_key"] = None  # 切换目标时清理不属于新目标的配置
            else:
                workflow = await repo.get_workflow(w_id)
                if workflow is None or not workflow.enabled:
                    raise ApiError("not_found", message=f"编排不存在或已停用: {w_id}")
                fields["agent_id"] = None
                fields["workflow_id"] = w_id
                fields["config_key"] = None

        for key in ("tier", "priority", "timeout_s", "window_start", "window_end", "config_key"):
            if key in body and key not in fields:  # 避免被上面的目标切换覆盖
                fields[key] = body[key]
        if "input" in body and isinstance(body["input"], dict):
            fields["input_json"] = repo.json_dumps(body["input"])
        if "enabled" in body:
            fields["status"] = "active" if body["enabled"] else "paused"

        if fields:
            await repo.update_schedule(schedule_id, **fields)
        row = await repo.get_schedule(schedule_id)
        if row is None:
            raise ApiError("not_found", message="调度计划不存在")
        if row.status == "active":
            self._register(row)
            await repo.update_schedule(
                row.id, next_run_at=self._next_fire(row.cron, row.timezone or "Asia/Shanghai")
            )
        else:
            self._unregister(row.id)
        return await self.get(row.id)

    async def delete(self, schedule_id: str) -> dict[str, Any]:
        self._unregister(schedule_id)
        deleted = await repo.delete_schedule(schedule_id)
        if not deleted:
            raise ApiError("not_found", message="调度计划不存在")
        return {"id": schedule_id, "deleted": True}

    # ---- 触发 ----

    @staticmethod
    def _in_window(row: Any) -> bool:
        """时间窗（HH:MM）校验；未配置视为全天可执行。"""
        if not row.window_start or not row.window_end:
            return True
        try:
            now = datetime.now(ZoneInfo(row.timezone or "Asia/Shanghai")).strftime("%H:%M")
        except Exception:  # noqa: BLE001
            return True
        start, end = row.window_start, row.window_end
        if start <= end:
            return start <= now <= end
        return now >= start or now <= end

    async def fire(self, schedule_id: str, *, force: bool = False) -> dict[str, Any]:
        row = await repo.get_schedule(schedule_id)
        if row is None:
            self._unregister(schedule_id)
            return {"schedule_id": schedule_id, "status": "missing"}
        if row.status != "active" and not force:
            return {"schedule_id": schedule_id, "status": "paused"}
        if not force and not self._in_window(row):
            await repo.update_schedule(
                row.id,
                next_run_at=self._next_fire(row.cron, row.timezone or "Asia/Shanghai"),
            )
            return {"schedule_id": row.id, "status": "outside_window"}

        # overlap skip：agent 查 Task 是否非终态，workflow 查 WorkflowRun 是否 running
        if row.overlap_policy == "skip" and not force:
            running = False
            if row.workflow_id:
                if row.last_run_id:
                    running = await is_workflow_run_running(row.last_run_id)
            else:
                if row.last_task_id:
                    last = await repo.get_task(row.last_task_id)
                    running = last is not None and last.status not in TERMINAL
            if running:
                logger.info(
                    "schedule_overlap_skipped",
                    extra={"event": "schedule_overlap_skipped", "schedule_id": row.id},
                )
                await repo.update_schedule(
                    row.id,
                    next_run_at=self._next_fire(row.cron, row.timezone or "Asia/Shanghai"),
                )
                return {"schedule_id": row.id, "status": "skipped_overlap"}

        if row.workflow_id:
            return await self._fire_workflow(row.id, row)
        return await self._fire_agent(row.id, row)

    async def _fire_agent(self, schedule_id: str, row: Any) -> dict[str, Any]:
        """触发单 Agent 计划：走 TaskService.create 并入队。"""
        config_id = None
        if row.config_key:
            config = await repo.get_agent_config_by_key(row.config_key)
            if config is not None:
                config_id = config.id
        payload = TaskCreateRequest(
            agent_id=row.agent_id,
            input=json_loads(row.input_json, {}),
            tier=row.tier if row.tier in {"interactive", "background"} else "background",
            timeout_s=row.timeout_s,
            config_id=config_id,
        )
        summary, _ = await self.task_service.create(
            payload, source="schedule", schedule_id=row.id
        )
        now = repo.utcnow_iso()
        await repo.update_schedule(
            schedule_id,
            last_run_at=now,
            last_run_id=summary["task_id"],
            last_run_type="task",
            last_task_id=summary["task_id"],
            next_run_at=self._next_fire(row.cron, row.timezone or "Asia/Shanghai"),
        )
        logger.info(
            "schedule_fired",
            extra={
                "event": "schedule_fired",
                "schedule_id": schedule_id,
                "target_type": "agent",
                "task_id": summary["task_id"],
            },
        )
        return {
            "schedule_id": schedule_id,
            "status": "queued",
            "target_type": "agent",
            "task_id": summary["task_id"],
        }

    async def _fire_workflow(self, schedule_id: str, row: Any) -> dict[str, Any]:
        """触发编排计划：走 Orchestrator.run 并建 WorkflowRun。"""
        if self.orchestrator is None:
            raise ApiError("internal", message="编排服务未就绪")
        result = await self.orchestrator.run(
            row.workflow_id, json_loads(row.input_json, {})
        )
        now = repo.utcnow_iso()
        await repo.update_schedule(
            schedule_id,
            last_run_at=now,
            last_run_id=result["run_id"],
            last_run_type="workflow",
            last_task_id=result["run_id"],  # legacy 字段复用
            next_run_at=self._next_fire(row.cron, row.timezone or "Asia/Shanghai"),
        )
        logger.info(
            "schedule_fired",
            extra={
                "event": "schedule_fired",
                "schedule_id": schedule_id,
                "target_type": "workflow",
                "run_id": result["run_id"],
            },
        )
        return {
            "schedule_id": schedule_id,
            "status": "running",
            "target_type": "workflow",
            "run_id": result["run_id"],
        }

    async def run_now(self, schedule_id: str) -> dict[str, Any]:
        return await self.fire(schedule_id, force=True)
