"""M5 验收：TaskQueue / Worker 串行、超时、取消、重试、恢复、异常隔离。"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel

from app.config import get_config
from app.db import repo
from app.domain.agents.base import (
    AgentDeps,
    AgentSpec,
    BaseAgent,
    ExecutionMode,
    Plan,
    ResourceLevel,
    RunContext,
    StepPlan,
)
from app.domain.agents.registry import AgentRegistry
from app.domain.runtime.task_queue import TaskQueue
from app.domain.runtime.worker import Worker
from app.infra.event_emitter import DbEventEmitter
from app.infra.ollama_client import NetworkError


class DummyInput(BaseModel):
    value: int = 0


class DummyOutput(BaseModel):
    value: int


SPEC = AgentSpec(
    name="dummy",
    version="0.1.0",
    description="测试 Agent",
    input_schema=DummyInput,
    output_schema=DummyOutput,
    execution_mode=ExecutionMode.ASYNC,
    default_model_profile="minicpm-think",
    allow_cloud=False,
    estimated_duration_ms=100,
    resource_level=ResourceLevel.LOW,
)


class UnusedGateway:
    def token_stats(self) -> dict[str, int]:
        return {}


def make_agent(
    *, failures: int = 0, delay: float = 0.0
) -> tuple[type[BaseAgent], dict[str, int]]:
    state = {"attempts": 0}

    class DummyAgent(BaseAgent):
        spec = SPEC

        async def validate_input(self, payload: dict) -> BaseModel:
            return DummyInput.model_validate(payload)

        async def plan(self, payload: BaseModel) -> Plan:
            return Plan(steps=[StepPlan(name="work", description="测试步骤")])

        async def run(self, payload: BaseModel, ctx: RunContext) -> BaseModel:
            state["attempts"] += 1
            if state["attempts"] <= failures:
                raise NetworkError("模拟网络失败")
            if delay:
                await asyncio.sleep(delay)
            await ctx.checkpoint("work", {"attempt": state["attempts"]})
            return DummyOutput(value=payload.value)  # type: ignore[attr-defined]

    return DummyAgent, state


def build_worker(
    agent_factory: Callable[[AgentDeps], BaseAgent],
    *,
    retry_max: int = 3,
    backoff: float = 0.0,
) -> tuple[Worker, TaskQueue, DbEventEmitter]:
    cfg = get_config()
    cfg.properties["task.retry.max"] = str(retry_max)
    cfg.properties["task.retry.backoff_base_s"] = str(backoff)
    registry = AgentRegistry()
    registry.register(SPEC, agent_factory)
    emitter = DbEventEmitter()
    deps = AgentDeps(model_gateway=UnusedGateway())  # type: ignore[arg-type]
    queue = TaskQueue()
    worker = Worker(queue, registry, deps, emitter, cfg=cfg)
    return worker, queue, emitter


async def make_task(value: int = 1, *, timeout_s: int = 30) -> Any:
    return await repo.create_task(
        idempotency_key=repo.new_id(),
        task_type="dummy",
        agent_id="dummy",
        input_data={"value": value},
        timeout_s=timeout_s,
    )


async def wait_until(predicate: Callable[[], Any], *, timeout: float = 3.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if await predicate():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("等待超时")


def test_queue_priority_and_fifo(temp_db: None) -> None:
    async def scenario() -> None:
        queue = TaskQueue()
        await queue.enqueue("bg-1", "background", priority=0)
        await queue.enqueue("bg-2", "background", priority=0)
        await queue.enqueue("interactive-1", "interactive", priority=0)
        await queue.enqueue("scheduled-1", "scheduled", priority=0)

        order = [(await queue.dequeue()) for _ in range(4)]
        assert order == ["interactive-1", "bg-1", "bg-2", "scheduled-1"]
        assert await queue.size() == 0

    asyncio.run(scenario())


def test_worker_executes_task_and_persists_run_steps_events(temp_db: None) -> None:
    async def scenario() -> None:
        factory, _ = make_agent()
        worker, queue, _ = build_worker(factory)
        task = await make_task(7)
        await queue.enqueue(task.id, "background")

        task_id = await queue.dequeue()
        await worker.run_task(task_id)

        refreshed = await repo.get_task(task.id)
        assert refreshed.status == "completed"
        runs = await repo.list_runs_for_task(task.id)
        assert len(runs) == 1 and runs[0].status == "succeeded"
        assert runs[0].seq == 1
        steps = await repo.list_steps(runs[0].id)
        assert [step.name for step in steps] == ["work"]
        assert steps[0].status == "succeeded"

        events = await repo.list_event_records("run", runs[0].id)
        assert [event.event_type for event in events] == ["run_started", "run_completed"]
        assert [event.seq for event in events] == [1, 2]
        assert await repo.load_checkpoint(runs[0].id) == {"attempt": 1}

    asyncio.run(scenario())


def test_worker_timeout_marks_failed(temp_db: None) -> None:
    async def scenario() -> None:
        factory, _ = make_agent(delay=5.0)
        worker, queue, _ = build_worker(factory, retry_max=0)
        task = await make_task(timeout_s=0)
        await queue.enqueue(task.id, "background")
        task_id = await queue.dequeue()
        await worker.run_task(task_id)

        refreshed = await repo.get_task(task.id)
        assert refreshed.status == "failed"
        run = await repo.latest_run(task.id)
        assert run.status == "failed" and run.error_type == "timeout"

    asyncio.run(scenario())


def test_worker_retry_reuses_same_run(temp_db: None) -> None:
    async def scenario() -> None:
        factory, state = make_agent(failures=1)
        worker, queue, _ = build_worker(factory, retry_max=1, backoff=0)
        task = await make_task(3)
        await queue.enqueue(task.id, "background")

        await worker._execute(await queue.dequeue())  # type: ignore[attr-defined]
        first_run = await repo.latest_run(task.id)
        assert state["attempts"] == 1
        assert first_run.status == "created"
        assert first_run.retry_count == 1
        assert (await repo.get_task(task.id)).status == "queued"

        await worker._execute(await queue.dequeue())  # type: ignore[attr-defined]
        final_run = await repo.latest_run(task.id)
        assert final_run.id == first_run.id  # 复用同一 Run
        assert final_run.status == "succeeded"
        assert final_run.retry_count == 1
        assert (await repo.get_task(task.id)).status == "completed"

    asyncio.run(scenario())


def test_worker_start_and_cancel_running_task(temp_db: None) -> None:
    async def scenario() -> None:
        factory, _ = make_agent(delay=5.0)
        worker, queue, _ = build_worker(factory)
        task = await make_task(timeout_s=30)
        await queue.enqueue(task.id, "background")
        await worker.start()

        async def running() -> bool:
            run = await repo.latest_run(task.id)
            return run is not None and run.status == "running"

        await wait_until(running)
        run = await repo.latest_run(task.id)
        await worker.cancel(run.id)

        async def cancelled() -> bool:
            return (await repo.get_task(task.id)).status == "cancelled"

        await wait_until(cancelled)
        assert (await repo.get_run(run.id)).status == "cancelled"
        await worker.stop(grace_seconds=1.0)

    asyncio.run(scenario())


def test_worker_recover_requeues_checkpoint_and_fails_interrupted(temp_db: None) -> None:
    async def scenario() -> None:
        factory, _ = make_agent()
        worker, queue, _ = build_worker(factory)

        task_a = await make_task(1)
        run_a = await repo.create_run(
            task_id=task_a.id,
            agent_id="dummy",
            agent_version="0.1.0",
            model_profile="minicpm-think",
            input_data={"value": 1},
            timeout_s=30,
        )
        await repo.update_run(run_a.id, status="running")
        await repo.update_task(task_a.id, status="running")
        await repo.save_checkpoint(run_a.id, "work", {"ok": True})

        task_b = await make_task(2)
        run_b = await repo.create_run(
            task_id=task_b.id,
            agent_id="dummy",
            agent_version="0.1.0",
            model_profile="minicpm-think",
            input_data={"value": 2},
            timeout_s=30,
        )
        await repo.update_run(run_b.id, status="running")
        await repo.update_task(task_b.id, status="running")

        task_c = await make_task(3)  # 保持 queued

        recovered = await worker.recover()

        assert recovered == [run_a.id]
        assert (await repo.get_run(run_a.id)).status == "created"
        assert (await repo.get_task(task_a.id)).status == "queued"
        run_b_after = await repo.get_run(run_b.id)
        assert run_b_after.status == "failed" and run_b_after.error_type == "interrupted"
        assert (await repo.get_task(task_b.id)).status == "failed"
        assert await queue.size() == 2  # task-a + task-c
        remaining = {await queue.dequeue(), await queue.dequeue()}
        assert remaining == {task_a.id, task_c.id}

    asyncio.run(scenario())


def test_worker_isolates_unknown_agent(temp_db: None) -> None:
    async def scenario() -> None:
        factory, _ = make_agent()
        worker, queue, _ = build_worker(factory)
        task = await repo.create_task(
            idempotency_key=repo.new_id(),
            task_type="missing",
            agent_id="missing_agent",
            input_data={},
        )
        await queue.enqueue(task.id, "background")
        await worker._execute(await queue.dequeue())  # type: ignore[attr-defined]
        assert (await repo.get_task(task.id)).status == "failed"

    asyncio.run(scenario())


# ---- P2：租约队列故障注入 ----


def test_claim_task_is_atomic(temp_db: None) -> None:
    async def scenario() -> None:
        task = await make_task(1)
        results = await asyncio.gather(
            repo.claim_task(task.id, "w1", 60),
            repo.claim_task(task.id, "w2", 60),
        )
        assert sum(results) == 1
        refreshed = await repo.get_task(task.id)
        assert refreshed.status == "running"
        assert refreshed.attempt == 1
        assert refreshed.lease_owner in {"w1", "w2"}

    asyncio.run(scenario())


def test_claim_respects_available_at(temp_db: None) -> None:
    async def scenario() -> None:
        from app.db.base import utc_after

        task = await repo.create_task(
            idempotency_key=repo.new_id(),
            task_type="dummy",
            agent_id="dummy",
            input_data={"value": 1},
            status="queued",
            available_at=utc_after(60),
            timeout_s=30,
        )
        assert await repo.claim_task(task.id, "w1", 60) is False
        assert (await repo.get_task(task.id)).status == "queued"

    asyncio.run(scenario())


def test_lease_expiry_takeover_with_checkpoint(temp_db: None) -> None:
    async def scenario() -> None:
        factory, _ = make_agent()
        worker, queue, _ = build_worker(factory)
        task = await make_task(1)
        assert await repo.claim_task(task.id, "stale-worker", 60)
        run = await repo.create_run(
            task_id=task.id,
            agent_id="dummy",
            agent_version="0.1.0",
            model_profile=None,
            input_data={"value": 1},
            timeout_s=30,
            lease_owner="stale-worker",
            lease_expires_at="2000-01-01T00:00:00Z",
        )
        await repo.update_run(run.id, status="running")
        await repo.save_checkpoint(run.id, "work", {"ok": True})
        await repo.update_task(task.id, lease_expires_at="2000-01-01T00:00:00Z")

        taken = await worker.scan_expired_leases()
        assert task.id in taken
        assert (await repo.get_task(task.id)).status == "queued"
        assert (await worker.queue.size()) == 1
        assert (await repo.get_run(run.id)).status == "created"

    asyncio.run(scenario())


def test_lease_expiry_without_checkpoint_fails_task(temp_db: None) -> None:
    async def scenario() -> None:
        factory, _ = make_agent()
        worker, _, _ = build_worker(factory)
        task = await make_task(1)
        assert await repo.claim_task(task.id, "stale-worker", 60)
        run = await repo.create_run(
            task_id=task.id,
            agent_id="dummy",
            agent_version="0.1.0",
            model_profile=None,
            input_data={"value": 1},
            timeout_s=30,
            lease_owner="stale-worker",
            lease_expires_at="2000-01-01T00:00:00Z",
        )
        await repo.update_run(run.id, status="running")
        await repo.update_task(task.id, lease_expires_at="2000-01-01T00:00:00Z")

        await worker.scan_expired_leases()
        refreshed = await repo.get_task(task.id)
        assert refreshed.status == "failed"
        assert refreshed.last_error == "lease_expired"
        assert (await repo.get_run(run.id)).status == "failed"

    asyncio.run(scenario())


def test_late_success_cannot_override_cancel(temp_db: None) -> None:
    async def scenario() -> None:
        task = await make_task(1)
        assert await repo.claim_task(task.id, "w1", 60)
        await repo.update_task(task.id, cancel_requested=True)
        ok = await repo.finish_task(task.id, "w1", "completed")
        assert ok is False
        assert (await repo.get_task(task.id)).status == "running"

    asyncio.run(scenario())


def test_retry_uses_available_at_without_sleeping(temp_db: None) -> None:
    async def scenario() -> None:
        factory, _ = make_agent(failures=1)
        worker, queue, _ = build_worker(factory, retry_max=1, backoff=30)
        task = await make_task(1)
        await worker._execute(task.id)  # type: ignore[attr-defined]

        refreshed = await repo.get_task(task.id)
        assert refreshed.status == "queued"
        assert refreshed.available_at and refreshed.available_at > repo.utcnow_iso()
        run = await repo.latest_run(task.id)
        assert run is not None and run.status == "created" and run.retry_count == 1
        # 未到 available_at，不再被领取
        assert await repo.claim_task(task.id, "w1", 60) is False

    asyncio.run(scenario())


def test_cancel_request_makes_queued_task_terminal_and_unclaimable(temp_db: None) -> None:
    async def scenario() -> None:
        task = await make_task(1)
        assert await repo.request_task_cancel(task.id) is True
        refreshed = await repo.get_task(task.id)
        assert refreshed.status == "cancelled"
        assert refreshed.cancel_requested is True
        assert refreshed.finished_at is not None
        assert await repo.claim_task(task.id, "w1", 60) is False

        # 兼容旧调用方只写 cancel_requested 的中间状态：Worker 必须负责收尾。
        pending = await make_task(2)
        await repo.update_task(pending.id, cancel_requested=True)
        factory, _ = make_agent()
        worker, _, _ = build_worker(factory)
        await worker._execute(pending.id)  # type: ignore[attr-defined]
        assert (await repo.get_task(pending.id)).status == "cancelled"

    asyncio.run(scenario())


def test_old_lease_cannot_heartbeat_finish_or_take_over_new_lease(temp_db: None) -> None:
    async def scenario() -> None:
        task = await make_task(1)
        assert await repo.claim_task(task.id, "w1", 60)
        run = await repo.create_run(
            task_id=task.id,
            agent_id="dummy",
            agent_version="0.1.0",
            model_profile=None,
            input_data={"value": 1},
            timeout_s=30,
            lease_owner="w1",
        )
        await repo.update_run(run.id, status="running")
        await repo.update_task(
            task.id, lease_owner="w2", lease_expires_at="2099-01-01T00:00:00Z"
        )

        assert await repo.heartbeat_task(task.id, "w1", 60) is False
        assert await repo.heartbeat_run(run.id, "w1", 60) is False
        assert await repo.finish_task(task.id, "w1", "completed") is False
        assert await repo.finish_run(run.id, "w1", "succeeded") is False
        assert await repo.takeover_expired_task(task.id, "w1") is False
        assert await repo.mark_task_lease_expired(
            task.id, "lease_expired", "w1", require_expired=True
        ) is False

        refreshed = await repo.get_task(task.id)
        assert refreshed.status == "running"
        assert refreshed.lease_owner == "w2"
        assert (await repo.get_run(run.id)).status == "running"

    asyncio.run(scenario())


def test_cancel_wins_over_failure_and_expired_takeover(temp_db: None) -> None:
    async def scenario() -> None:
        factory, _ = make_agent()
        worker, _, _ = build_worker(factory)
        task = await make_task(1)
        assert await repo.claim_task(task.id, "stale-worker", 60)
        run = await repo.create_run(
            task_id=task.id,
            agent_id="dummy",
            agent_version="0.1.0",
            model_profile=None,
            input_data={"value": 1},
            timeout_s=30,
            lease_owner="stale-worker",
        )
        await repo.update_run(run.id, status="running")
        await repo.save_checkpoint(run.id, "work", {"ok": True})
        await repo.update_task(task.id, lease_expires_at="2000-01-01T00:00:00Z")
        await repo.request_task_cancel(task.id)
        await repo.request_run_cancel(run.id)

        assert await repo.heartbeat_task(task.id, "stale-worker", 60) is False
        assert await repo.finish_task(task.id, "stale-worker", "failed") is False
        await worker.scan_expired_leases()

        refreshed = await repo.get_task(task.id)
        assert refreshed.status == "cancelled"
        assert refreshed.lease_owner is None
        assert (await repo.get_run(run.id)).status == "cancelled"
        assert await worker.queue.size() == 0

    asyncio.run(scenario())


def test_scheduled_task_cannot_activate_before_due_or_after_cancel(temp_db: None) -> None:
    async def scenario() -> None:
        future = await repo.create_task(
            idempotency_key=repo.new_id(),
            task_type="dummy",
            agent_id="dummy",
            input_data={},
            status="scheduled",
            scheduled_at="2099-01-01T00:00:00Z",
        )
        assert await repo.activate_scheduled_task(future.id) is False
        assert (await repo.get_task(future.id)).status == "scheduled"

        due = await repo.create_task(
            idempotency_key=repo.new_id(),
            task_type="dummy",
            agent_id="dummy",
            input_data={},
            status="scheduled",
            scheduled_at="2000-01-01T00:00:00Z",
        )
        assert await repo.request_task_cancel(due.id) is True
        assert await repo.activate_scheduled_task(due.id) is False
        assert (await repo.get_task(due.id)).status == "cancelled"

    asyncio.run(scenario())
