"""多槽 Worker（P7 §6.7）。

三个槽位：model（并发=1，配合 Lane）、io（并发=2，网络/磁盘）、cpu（并发=1，本地解析）。
每个槽独立 loop，TaskQueue 共享；dequeue 时按 agent 的 resource_class 分发。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import socket
import uuid
from datetime import datetime, timezone
from typing import Any

from pydantic import ValidationError

from app.config import Config, get_config
from app.db import repo
from app.db.base import utcnow_iso
from app.db.repo import json_loads
from app.domain.agents.base import AgentDeps, ResourceClass, RunContext
from app.domain.agents._sdk.base import ConfigMissingError
from app.domain.agents.registry import AgentRegistry, UnknownAgentError
from app.domain.runtime.task_queue import TaskQueue
from app.infra.checkpoint_store import DbCheckpointStore
from app.infra.gateway.context import CallContext, CallSource, Priority, use_call_context
from app.infra.ollama_client import NetworkError, ServerError
from app.infra.providers.base import ModelNotConfigured
from app.infra.search import SearchError
from app.infra.verifier import OutputValidationError

logger = logging.getLogger(__name__)

RETRYABLE = {"timeout", "network", "server_5xx", "rate_limited", "output_invalid"}
TASK_TERMINAL_STATUSES = {"completed", "failed", "cancelled"}


def _is_due(scheduled_at: str) -> bool:
    """ISO8601 定时时间是否已到期（兼容 Z 与 +00:00）。"""
    try:
        parsed = datetime.fromisoformat(scheduled_at.replace("Z", "+00:00"))
    except ValueError:
        return True
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed <= datetime.now(timezone.utc)


# 槽位配置：槽名 -> 并发数
DEFAULT_SLOT_WEIGHTS: dict[str, int] = {
    "model": 1,  # model 槽严格串行（配合 Lane）
    "io": 2,     # io 槽可 2 并发（网络/磁盘互不干扰）
    "cpu": 1,    # cpu 槽串行（大 PDF 解析等）
}

# resource_class -> 槽名
RESOURCE_TO_SLOT: dict[ResourceClass, str] = {
    ResourceClass.MODEL: "model",
    ResourceClass.IO: "io",
    ResourceClass.CPU: "cpu",
}


class MultiSlotWorker:
    """多槽 Worker（替代旧 Worker）。

    兼容旧 Worker 接口：start/stop/recover/run_task/cancel 全部保留。
    """

    def __init__(
        self,
        queue: TaskQueue,
        registry: AgentRegistry,
        deps: AgentDeps,
        event_emitter: Any,
        *,
        checkpoint_store: DbCheckpointStore | None = None,
        cfg: Config | None = None,
    ) -> None:
        self.queue = queue
        self.registry = registry
        self.deps = deps
        self.emitter = event_emitter
        self.checkpoints = checkpoint_store or DbCheckpointStore()
        cfg = cfg or get_config()
        self.retry_max = cfg.get_int("task.retry.max", 3)
        self.backoff_base_s = cfg.get_float("task.retry.backoff_base_s", 2.0)
        self.backoff_max_s = cfg.get_float("task.retry.backoff_max_s", 60.0)
        self.grace_seconds = cfg.get_float("task.worker.grace_seconds", 30.0)
        self.lease_seconds = cfg.get_float("task.lease.duration_s", 120.0)
        self.heartbeat_seconds = cfg.get_float("task.lease.heartbeat_s", 20.0)
        self.scan_interval_s = cfg.get_float("task.lease.scan_interval_s", 10.0)
        # 稳定 Worker 标识：hostname:pid:boot_uuid
        self.worker_id = (
            f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
        )

        # 槽位 semaphore（控制各槽内部并发）
        self._slot_sems: dict[str, asyncio.Semaphore] = {
            name: asyncio.Semaphore(count)
            for name, count in DEFAULT_SLOT_WEIGHTS.items()
        }

        self._stopping = False
        self._slot_tasks: dict[str, asyncio.Task] = {}
        self._wake = asyncio.Event()
        self._running: dict[str, RunContext] = {}
        self._heartbeats: dict[str, asyncio.Task] = {}
        self._maintenance_task: asyncio.Task | None = None

    # ---- 生命周期 ----

    async def start(self) -> None:
        if self._slot_tasks:
            return
        self._stopping = False
        for slot_name in ("model", "io", "cpu"):
            self._slot_tasks[slot_name] = asyncio.create_task(self._slot_loop(slot_name))
        self._maintenance_task = asyncio.create_task(self._maintenance_loop())

    async def stop(self, grace_seconds: float | None = None) -> None:
        grace = self.grace_seconds if grace_seconds is None else grace_seconds
        self._stopping = True
        self._wake.set()
        if self._maintenance_task is not None:
            self._maintenance_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._maintenance_task
            self._maintenance_task = None
        # 等待所有槽 loop 退出
        for task in self._slot_tasks.values():
            if not task.done():
                try:
                    await asyncio.wait_for(task, timeout=grace)
                except asyncio.TimeoutError:
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await task
        # 强制取消所有运行中任务（_execute 在 stopping 状态下会释放租约回队列）
        for run_id in list(self._running):
            await self.cancel(run_id)
        for hb in list(self._heartbeats.values()):
            hb.cancel()
        self._heartbeats.clear()
        self._slot_tasks.clear()

    async def _slot_loop(self, slot_name: str) -> None:
        """槽循环：任何单轮异常都不允许让循环退出（否则该槽任务永久排队）。"""
        while not self._stopping:
            try:
                await self._slot_iteration(slot_name)
            except asyncio.CancelledError:
                if self._stopping:
                    return
                # 单次执行被取消不应终止槽循环
                continue
            except Exception as exc:  # noqa: BLE001
                logger.error(
                    "worker_slot_loop_error",
                    extra={
                        "event": "worker_slot_loop_error",
                        "slot": slot_name,
                        "error_type": type(exc).__name__,
                    },
                    exc_info=exc,
                )
                await asyncio.sleep(1.0)

    async def _slot_iteration(self, slot_name: str) -> None:
        """单轮：取一个任务，非本槽负责则归还，负责则执行。

        dequeue 之后的任何异常都必须把任务放回队列，否则任务会从内存队列
        消失但 DB 仍为 queued，表现为「一直排队中」。
        """
        sem = self._slot_sems[slot_name]
        task_id = await self.queue.dequeue()
        if task_id is None:
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=0.1)
            except asyncio.TimeoutError:
                pass
            self._wake.clear()
            return

        try:
            await self._dispatch(task_id, slot_name, sem)
        except asyncio.CancelledError:
            await self._requeue_if_queued(task_id)
            raise
        except Exception:
            await self._requeue_if_queued(task_id)
            raise

    async def _dispatch(self, task_id: str, slot_name: str, sem: asyncio.Semaphore) -> None:
        # 获取 task，检查 resource_class 是否匹配当前槽
        task = await repo.get_task(task_id)
        if task is None or task.status != "queued" or task.cancel_requested:
            if task is not None and task.status == "queued" and task.cancel_requested:
                await repo.cancel_queued_task(task_id)
            return

        try:
            spec = self.registry.get_spec(task.agent_id)
        except UnknownAgentError:
            await repo.update_task(task.id, status="failed", finished_at=utcnow_iso())
            return

        target_slot = RESOURCE_TO_SLOT.get(spec.resource_class, "model")
        if target_slot != slot_name:
            # 交给负责该槽的 loop；稍作等待，避免目标槽异常时多槽忙等空转
            await asyncio.sleep(0.05)
            await self.queue.enqueue(task.id, task.tier, task.priority)
            return

        # 获取槽位并发许可
        await sem.acquire()
        try:
            # P2：条件 UPDATE 领取租约；已被其他槽/进程领取时直接放弃
            if not await repo.claim_task(
                task_id, self.worker_id, self.lease_seconds
            ):
                logger.debug(
                    "worker_claim_skipped",
                    extra={"event": "worker_claim_skipped", "task_id": task_id},
                )
                return
            await self._execute(task_id)
        except asyncio.CancelledError:
            if self._stopping:
                raise
        except Exception as exc:  # noqa: BLE001
            logger.error(
                "worker_slot_error",
                extra={
                    "event": "worker_slot_error",
                    "slot": slot_name,
                    "error_type": type(exc).__name__,
                },
                exc_info=exc,
            )
            # 必须上抛：由 _slot_iteration 把仍为 queued 的任务放回队列，
            # 否则任务会从内存队列消失但 DB 永远是 queued。
            raise
        finally:
            sem.release()

    async def _requeue_if_queued(self, task_id: str) -> None:
        """异常兜底：任务仍为 queued 就重新入队，避免从队列中静默消失。"""
        try:
            task = await repo.get_task(task_id)
            if task is not None and task.status == "queued":
                await self.queue.enqueue(task.id, task.tier, task.priority)
        except Exception as exc:  # noqa: BLE001
            logger.error(
                "worker_requeue_failed",
                extra={"event": "worker_requeue_failed", "error_type": type(exc).__name__},
                exc_info=exc,
            )

    async def requeue_orphans(self) -> int:
        """把 DB 中已到期的 queued 任务重新入队（启动/看门狗兜底）。

        P1：未到 scheduled_at 的任务绝不提前入队，定时职责归调度器。
        """
        queued = await repo.list_tasks_by_status("queued")
        known = {item["task_id"] for item in self.queue.snapshot()}
        count = 0
        for task in queued:
            if task.id in known:
                continue
            if task.scheduled_at and not _is_due(task.scheduled_at):
                continue
            if task.available_at and not _is_due(task.available_at):
                continue
            await self.queue.enqueue(task.id, task.tier, task.priority)
            count += 1
        if count:
            logger.warning(
                "worker_orphan_tasks_requeued",
                extra={"event": "worker_orphan_tasks_requeued", "count": count},
            )
        return count

    # ---- 执行（与旧 Worker 基本一致） ----

    async def _execute(self, task_id: str) -> None:
        task = await repo.get_task(task_id)
        if task is not None and task.cancel_requested and task.status in {"queued", "scheduled"}:
            await repo.cancel_queued_task(task_id)
            return
        # 兼容直接调用 _execute 的路径（测试/手动触发）：先原子领取租约
        if task is not None and task.status == "queued":
            if not await repo.claim_task(task_id, self.worker_id, self.lease_seconds):
                return
            task = await repo.get_task(task_id)
        if (
            task is None
            or task.status != "running"
            or task.lease_owner != self.worker_id
        ):
            return

        try:
            spec = self.registry.get_spec(task.agent_id)
        except UnknownAgentError:
            await repo.finish_task(task.id, self.worker_id, "failed", last_error="unknown_agent")
            logger.error(
                "worker_unknown_agent",
                extra={"event": "worker_unknown_agent", "error_type": "invalid_input"},
            )
            return
        run = await repo.latest_run(task.id)
        task_input = json_loads(task.input, {})
        if run is None or run.status not in {"created", "retrying"}:
            run = await repo.create_run(
                task_id=task.id,
                agent_id=task.agent_id,
                agent_version=spec.version,
                # P8：模型由配置提供，不再使用 SPEC 中写死的 default_model_profile
                model_profile=task_input.get("model") or None,
                input_data=task_input,
                timeout_s=task.timeout_s,
                # P1：编排步骤级模型覆盖透传到 Run
                model_overrides=json_loads(task.model_overrides_json, None),
                lease_owner=self.worker_id,
                lease_expires_at=repo.utc_after(self.lease_seconds),
            )
        else:
            await repo.update_run(
                run.id,
                status="running",
                lease_owner=self.worker_id,
                lease_expires_at=repo.utc_after(self.lease_seconds),
            )

        now = utcnow_iso()
        # 状态已由 claim_task 置为 running；这里补齐 Run 与心跳
        await repo.update_run(run.id, status="running", started_at=now)
        await self.emitter.emit(
            "run", run.id, "run_started", {"run_id": run.id, "task_id": task.id}
        )
        heartbeat = asyncio.create_task(self._heartbeat_loop(task.id, run.id))
        self._heartbeats[run.id] = heartbeat

        steps = []

        try:
            # 实例化也放进 try：Agent 无法构造时必须把任务标记失败，
            # 不能让异常冒泡导致任务永久停在 running。
            agent = self.registry.instantiate(task.agent_id, self.deps)
            ctx = RunContext(run.id, task.id, task.timeout_s, self.emitter, self.checkpoints)
            ctx.task = asyncio.current_task()
            self._running[run.id] = ctx

            payload = await agent.validate_input(json_loads(task.input, {}))
            plan = await agent.plan(payload)
            existing = await repo.list_steps(run.id)
            if existing:
                steps = existing
            else:
                for order, step in enumerate(plan.steps):
                    steps.append(await repo.create_step(run.id, step.name, order))

            overrides = json_loads(run.model_overrides_json, None)
            call_ctx = CallContext(
                call_id=repo.new_id(),
                source=CallSource.AGENT,
                priority=Priority.BATCH if task.tier != "interactive" else Priority.REALTIME,
                task_id=task.id,
                run_id=run.id,
                agent_id=task.agent_id,
                api_key_id=getattr(task, "api_key_id", None),
                model_overrides=overrides if isinstance(overrides, dict) else {},
            )
            # 覆盖与关联 ID 必须覆盖 validate/plan 之后的整个 run；
            # use_call_context 在退出时恢复旧值，避免并发任务互相污染。
            with use_call_context(call_ctx):
                result = await asyncio.wait_for(
                    agent.run(payload, ctx), timeout=task.timeout_s
                )
            finished = utcnow_iso()
            for step in steps:
                await repo.update_step(step.id, status="succeeded", finished_at=finished)
            # P2：条件回写——若已被取消/接管，晚到成功不能覆盖终态
            completed = await repo.finish_task_and_run(
                task.id,
                run.id,
                self.worker_id,
                "completed",
                output_json=repo.json_dumps(result.model_dump()),
            )
            if completed:
                await self.emitter.emit(
                    "run",
                    run.id,
                    "run_completed",
                    {"run_id": run.id, "status": "succeeded", "result": result.model_dump()},
                )
            else:
                # 取消标志与成功竞争时，以取消终态一次性提交。
                cancelled = await repo.finish_task_and_run(
                    task.id, run.id, self.worker_id, "cancelled"
                )
                if cancelled:
                    await self.emitter.emit(
                        "run",
                        run.id,
                        "run_completed",
                        {"run_id": run.id, "status": "cancelled", "result": {}},
                    )
        except asyncio.TimeoutError:
            await self._handle_failure(task, run, "timeout")
        except asyncio.CancelledError:
            finished = utcnow_iso()
            if self._stopping:
                # 优雅停机：释放租约并回到 queued，重启后接管
                await repo.requeue_task(task.id, self.worker_id)
                await repo.reset_run_for_takeover(run.id)
                await self.emitter.emit(
                    "run",
                    run.id,
                    "warning",
                    {"code": "requeued_on_shutdown", "message": "服务停止，任务已释放租约并重新排队"},
                )
            else:
                await repo.finish_task_and_run(
                    task.id, run.id, self.worker_id, "cancelled"
                )
                await self.emitter.emit(
                    "run",
                    run.id,
                    "run_completed",
                    {"run_id": run.id, "status": "cancelled", "result": {}},
                )
            raise
        except ValidationError:
            await self._handle_failure(task, run, "invalid_input")
        except (ConfigMissingError, ModelNotConfigured) as exc:
            # 未配置模型 / 外部服务：显式发 error 事件，前端可读具体缺哪一项
            await self.emitter.emit(
                "run",
                run.id,
                "error",
                {"code": "config_missing", "message": str(exc)},
            )
            await self._handle_failure(task, run, "config_missing")
        except Exception as exc:
            await self._handle_failure(task, run, self.classify_error(exc))
        finally:
            self._running.pop(run.id, None)
            hb = self._heartbeats.pop(run.id, None)
            if hb is not None:
                hb.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await hb

    async def run_task(self, task_id: str) -> str:
        """同步执行单个任务并返回 run_id（测试/手动触发用）。"""
        await self._execute(task_id)
        run = await repo.latest_run(task_id)
        return run.id if run else ""

    @staticmethod
    def classify_error(exc: Exception) -> str:
        if isinstance(exc, (NetworkError, SearchError)):
            return "network"
        if isinstance(exc, ServerError):
            return "server_5xx"
        if isinstance(exc, OutputValidationError):
            return "output_invalid"
        return "internal"

    async def _handle_failure(self, task: Any, run: Any, error_type: str) -> None:
        retry_count = run.retry_count + 1
        task = await repo.get_task(task.id) or task
        within_attempts = int(getattr(task, "attempt", 0)) < int(
            getattr(task, "max_attempts", self.retry_max + 1)
        )
        if (
            not task.cancel_requested
            and error_type in RETRYABLE
            and retry_count <= self.retry_max
            and within_attempts
        ):
            delay = min(
                self.backoff_base_s * (2 ** (retry_count - 1)), self.backoff_max_s
            )
            # 不占用 retrying 状态睡眠：写 available_at，由到期扫描器重新入队
            retry_ok = await repo.schedule_retry_task(
                task.id, self.worker_id, delay, error_type
            )
            if retry_ok:
                await repo.update_run(
                    run.id,
                    status="created",
                    error_type=error_type,
                    retry_count=retry_count,
                    lease_owner=None,
                    lease_expires_at=None,
                    heartbeat_at=None,
                    finished_at=None,
                )
                await self.emitter.emit(
                    "run",
                    run.id,
                    "warning",
                    {
                        "code": "retrying",
                        "message": f"任务失败，{delay:.0f}s 后准备第 {retry_count} 次重试",
                    },
                )
                if delay <= 0:
                    await self.queue.enqueue(task.id, task.tier, task.priority)
                return
        final_task_status = "cancelled" if task.cancel_requested else "failed"
        finished = await repo.finish_task_and_run(
            task.id,
            run.id,
            self.worker_id,
            final_task_status,
            error_type=None if final_task_status == "cancelled" else error_type,
            retry_count=retry_count,
        )
        if not finished:
            latest = await repo.get_task(task.id)
            if latest is not None and latest.status in TASK_TERMINAL_STATUSES:
                return
        await self.emitter.emit(
            "run",
            run.id,
            "error",
            {"code": error_type, "message": "任务执行失败", "run_id": run.id},
        )
        logger.warning(
            "worker_task_failed",
            extra={
                "event": "worker_task_failed",
                "task_id": task.id,
                "run_id": run.id,
                "error_type": error_type,
            },
        )

    async def _heartbeat_loop(self, task_id: str, run_id: str) -> None:
        """定期续租；续租失败说明租约已被接管，立即停止本地执行。"""
        while True:
            await asyncio.sleep(self.heartbeat_seconds)
            task_ok = await repo.heartbeat_task(
                task_id, self.worker_id, self.lease_seconds
            )
            run_ok = await repo.heartbeat_run(
                run_id, self.worker_id, self.lease_seconds
            )
            if not (task_ok and run_ok):
                logger.warning(
                    "worker_lease_lost",
                    extra={
                        "event": "worker_lease_lost",
                        "task_id": task_id,
                        "run_id": run_id,
                    },
                )
                ctx = self._running.get(run_id)
                if ctx is not None and ctx.task is not None and not ctx.task.done():
                    ctx.task.cancel()
                return

    # ---- P2：到期任务 / 过期租约维护 ----

    async def _maintenance_loop(self) -> None:
        last_scan = 0.0
        import time as _time

        while not self._stopping:
            try:
                await self.requeue_due()
                if _time.monotonic() - last_scan >= self.scan_interval_s:
                    await self.scan_expired_leases()
                    last_scan = _time.monotonic()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.error(
                    "worker_maintenance_error",
                    extra={"event": "worker_maintenance_error", "error_type": type(exc).__name__},
                    exc_info=exc,
                )
            await asyncio.sleep(1.0)

    async def requeue_due(self) -> int:
        """把 DB 中已到 available_at 的 queued 任务补入内存队列。"""
        due = await repo.list_due_queued_tasks(limit=200)
        known = {item["task_id"] for item in self.queue.snapshot()}
        added = 0
        for task in due:
            if task.id in known:
                continue
            await self.queue.enqueue(task.id, task.tier, task.priority)
            added += 1
        if added:
            logger.debug(
                "worker_due_tasks_requeued",
                extra={"event": "worker_due_tasks_requeued", "count": added},
            )
        return added

    async def scan_expired_leases(self) -> list[str]:
        """接管心跳停止/进程崩溃后租约过期的 running 任务。"""
        taken: list[str] = []
        for task in await repo.list_expired_running_tasks():
            run = await repo.latest_run(task.id)
            # 本地仍持有且心跳正常的任务不接管
            if task.lease_owner == self.worker_id and run is not None and run.id in self._running:
                continue
            recoverable = False
            if run is not None:
                if await self.checkpoints.load(run.id) is not None:
                    recoverable = True
                else:
                    summary = await repo.batch_item_summary(task.id)
                    recoverable = summary.get("total", 0) > 0
            if recoverable and await repo.takeover_expired_task(task.id, task.lease_owner):
                current = await repo.get_task(task.id)
                if current is not None and current.status == "cancelled":
                    if run is not None:
                        await repo.reset_run_for_takeover(run.id, cancelled=True)
                    continue
                if run is not None:
                    await repo.reset_run_for_takeover(run.id)
                await self.queue.enqueue(task.id, task.tier, task.priority)
                taken.append(task.id)
                logger.warning(
                    "worker_lease_taken_over",
                    extra={
                        "event": "worker_lease_taken_over",
                        "task_id": task.id,
                        "stale_owner": task.lease_owner,
                    },
                )
                if run is not None:
                    await self.emitter.emit(
                        "run",
                        run.id,
                        "warning",
                        {
                            "code": "lease_expired",
                            "message": "执行租约过期，已从断点/台账恢复",
                        },
                    )
            else:
                # 仍保持 running 并原子标记失败；不能先改成 queued，否则会留下
                # 可被再次领取的孤儿任务，且旧 Run 可能继续写结果。
                marked = await repo.mark_task_lease_expired(
                    task.id, "lease_expired", task.lease_owner, require_expired=True
                )
                if not marked:
                    continue
                if run is not None:
                    await self.emitter.emit(
                        "run",
                        run.id,
                        "error",
                        {
                            "code": "lease_expired",
                            "message": "执行租约过期且无安全恢复点，任务标记失败",
                        },
                    )
                logger.warning(
                    "worker_lease_expired_failed",
                    extra={
                        "event": "worker_lease_expired_failed",
                        "task_id": task.id,
                        "stale_owner": task.lease_owner,
                    },
                )
        if taken:
            self._wake.set()
        return taken

    async def cancel(self, run_id: str) -> None:
        """主动取消：置取消信号并强制取消 asyncio 任务。"""
        ctx = self._running.get(run_id)
        if ctx is not None:
            ctx.cancel.set()
            if ctx.task is not None and not ctx.task.done():
                ctx.task.cancel()
            return

        run = await repo.get_run(run_id)
        if run is None or run.status not in {
            "created",
            "running",
            "waiting_io",
            "retrying",
        }:
            return
        finished = utcnow_iso()
        await repo.update_run(
            run.id,
            status="cancelled",
            finished_at=finished,
            lease_owner=None,
            lease_expires_at=None,
            heartbeat_at=None,
        )
        await repo.update_task(
            run.task_id,
            status="cancelled",
            finished_at=finished,
            cancel_requested=True,
            lease_owner=None,
            lease_expires_at=None,
            heartbeat_at=None,
        )

    async def recover(self) -> list[str]:
        """重建队列：running 有 checkpoint → created，否则 interrupted。"""
        recovered: list[str] = []
        enqueued: set[str] = set()

        for run in await repo.list_runs_by_status("running"):
            checkpoint = await self.checkpoints.load(run.id)
            if checkpoint is not None:
                await repo.reset_run_for_takeover(run.id)
                await repo.update_task(
                    run.task_id,
                    status="queued",
                    available_at=utcnow_iso(),
                    lease_owner=None,
                    lease_expires_at=None,
                    heartbeat_at=None,
                    finished_at=None,
                )
                task = await repo.get_task(run.task_id)
                if task is not None and task.id not in enqueued:
                    await self.queue.enqueue(task.id, task.tier, task.priority)
                    enqueued.add(task.id)
                recovered.append(run.id)
            else:
                # 批处理台账也可作为恢复点
                summary = await repo.batch_item_summary(run.task_id)
                if summary.get("total", 0) > 0:
                    await repo.reset_run_for_takeover(run.id)
                    await repo.update_task(
                        run.task_id,
                        status="queued",
                        available_at=utcnow_iso(),
                        lease_owner=None,
                        lease_expires_at=None,
                        heartbeat_at=None,
                        finished_at=None,
                    )
                    task = await repo.get_task(run.task_id)
                    if task is not None and task.id not in enqueued:
                        await self.queue.enqueue(task.id, task.tier, task.priority)
                        enqueued.add(task.id)
                    recovered.append(run.id)
                    continue
                await repo.mark_task_lease_expired(run.task_id, "interrupted")
                continue
        for task in await repo.list_tasks_by_status("queued"):
            if task.id in enqueued:
                continue
            if task.scheduled_at and not _is_due(task.scheduled_at):
                continue
            if task.available_at and not _is_due(task.available_at):
                continue
            await self.queue.enqueue(task.id, task.tier, task.priority)
            enqueued.add(task.id)

        if enqueued:
            logger.info(
                "worker_queue_restored",
                extra={"event": "worker_queue_restored", "count": len(enqueued)},
            )
        if recovered:
            logger.info(
                "worker_recovered",
                extra={"event": "worker_recovered", "recovered": len(recovered)},
            )
        return recovered


# 向后兼容：旧代码可能引用 Worker
Worker = MultiSlotWorker
