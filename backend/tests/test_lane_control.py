"""P8：Lane 队列控制 & 日志补全测试。

覆盖：排队中取消、插队、cancel/preempt 返回值、snapshot 明细、CallRecord 完整性。
在途 CancelledError 的端到端行为由 model_gateway 集成测试覆盖，这里不造复杂 task 嵌套。
"""

from __future__ import annotations

import asyncio
import time

import pytest

from app.infra.gateway.context import CallContext, Priority
from app.infra.gateway.lane import (
    CallCancelled,
    CallRequest,
    InFlightCall,
    Lane,
    LaneConfig,
    LaneManager,
)


# ===== 场景 1：排队中取消 → 抛 CallCancelled =====


def test_cancel_waiting_raises_call_cancelled() -> None:
    lane = Lane("p1", LaneConfig(max_concurrency=1, queue_timeout_s=60))

    async def body() -> None:
        # 先占住并发槽
        holder = CallRequest("hold", Priority.SYSTEM, 60)
        await lane.acquire(holder)

        # 第二个请求排队
        waiter = CallRequest("wait", Priority.BATCH, 60)

        # 屏障：确保 waiter 已进入 waiting 字典
        async def _waiter_ready() -> None:
            for _ in range(200):
                if "wait" in lane._waiting:  # type: ignore[attr-defined]
                    return
                await asyncio.sleep(0.005)
            raise AssertionError("waiter 未及时入队")

        task = asyncio.create_task(lane.acquire(waiter))
        await _waiter_ready()

        assert lane.cancel("wait")

        # cancel_event 被 set → _acquire_with_cancel 应该立即中断 semaphore 等待
        # 这里用短超时确保不会真的阻塞
        with pytest.raises(CallCancelled):
            await asyncio.wait_for(task, timeout=1.0)

        lane.release("hold", success=True)
        await asyncio.sleep(0.02)
        assert lane.snapshot().queue_size == 0

    asyncio.run(body())


# ===== 场景 2：cancel 不存在的 req_id 返回 False =====


def test_cancel_missing_returns_false() -> None:
    lane = Lane("p1")
    assert lane.cancel("nope") is False


def test_preempt_missing_returns_false() -> None:
    lane = Lane("p1")
    assert lane.preempt("nope") is False


# ===== 场景 3：插队 → 目标变队首 =====


def test_preempt_promotes_priority() -> None:
    lane = Lane("p1", LaneConfig(max_concurrency=1, queue_timeout_s=60))

    async def body() -> None:
        # 占槽
        holder = CallRequest("hold", Priority.SYSTEM, 60)
        await lane.acquire(holder)

        # 手动入队两个，避免 acquire 触发等待
        r1 = CallRequest("r1", Priority.IDLE, 60)
        r2 = CallRequest("r2", Priority.BATCH, 60)
        async with lane._lock:  # type: ignore[attr-defined]
            lane._waiting["r1"] = r1  # type: ignore[attr-defined]
            lane._waiting["r2"] = r2  # type: ignore[attr-defined]

        # 初始：BATCH(3) < IDLE(4)，队首是 r2
        snap1 = lane.snapshot()
        assert snap1.waiting[0].req_id == "r2"

        # 插队 r1
        assert lane.preempt("r1")
        snap2 = lane.snapshot()
        assert snap2.waiting[0].req_id == "r1"
        assert snap2.waiting[0].priority == Priority.REALTIME

        lane.release("hold", success=True)

    asyncio.run(body())


# ===== 场景 4：Lane.snapshot 携带 ctx 明细 =====


def test_snapshot_includes_ctx() -> None:
    lane = Lane("p1")
    ctx = CallContext(call_id="xyz", source="chat", agent_id="demo-agent", task_id="t-1")

    async def body() -> None:
        req = CallRequest("r1", Priority.API, 60, ctx=ctx)
        async with lane._lock:  # type: ignore[attr-defined]
            lane._waiting["r1"] = req  # type: ignore[attr-defined]
        snap = lane.snapshot()
        assert len(snap.waiting) == 1
        assert snap.waiting[0].ctx is ctx
        assert snap.waiting[0].ctx.agent_id == "demo-agent"
        assert snap.waiting[0].ctx.source == "chat"

    asyncio.run(body())


def test_inflight_recorded_with_ctx() -> None:
    lane = Lane("p1")
    ctx = CallContext(call_id="xyz", source="agent", run_id="run-99")

    async def body() -> None:
        req = CallRequest("r1", Priority.SYSTEM, 60, ctx=ctx)
        await lane.acquire(req)
        lane.bind_task("r1", None)
        snap = lane.snapshot()
        assert len(snap.in_flight) == 1
        assert snap.in_flight[0].ctx is ctx
        lane.release("r1", success=True)

    asyncio.run(body())


# ===== 场景 5：LaneManager 默认配置 —— 本地=1 云端=4 =====


def test_lane_manager_default_concurrency() -> None:
    mgr = LaneManager()
    l1 = mgr.get_or_create("ollama-local", provider_type="ollama")
    l2 = mgr.get_or_create("cloud", provider_type="openai_compat")
    assert l1.cfg.max_concurrency == 1
    assert l2.cfg.max_concurrency == 4
    all_snaps = mgr.snapshot_all()
    assert "ollama-local" in all_snaps
    assert "cloud" in all_snaps


# ===== 场景 6：bind_task 不影响 inflight 其他字段 =====


def test_bind_task_after_acquire() -> None:
    lane = Lane("p1")

    async def body() -> None:
        req = CallRequest("r1", Priority.SYSTEM, 60)
        await lane.acquire(req)
        snap_before = lane.snapshot()
        assert snap_before.in_flight[0].task is None

        lane.bind_task("r1", None)  # bind None 也能过
        snap_after = lane.snapshot()
        assert snap_after.in_flight[0].task is None
        # acquire 成功，无在途 inflight
        lane.release("r1", success=True)

    asyncio.run(body())


# ===== 场景 7：cancel 在 inflight 里 task=None 也能走通（孤儿清理） =====


def test_cancel_inflight_no_task_drops_orphan() -> None:
    lane = Lane("p1")

    async def body() -> None:
        req = CallRequest("r1", Priority.SYSTEM, 60)
        await lane.acquire(req)
        # 不 bind task，直接取消 → 走 orphan 清理分支
        assert lane.cancel("r1")
        # 给 _release_and_wake 时间
        await asyncio.sleep(0.05)
        assert lane.snapshot().in_flight == []
        assert lane.snapshot().queue_size == 0

    asyncio.run(body())


# ===== 场景 8：CallRecord 字段完整性（P8 新增的 ts_started/attempt 不是 None） =====


def test_callrecord_fields_are_populated() -> None:
    from app.infra.gateway.recorder import CallRecord

    rec = CallRecord(
        call_id="abcd",
        ts_queued="2026-12-02T10:00:00Z",
        ts_started="2026-12-02T10:00:01Z",
        ts_finished="2026-12-02T10:00:02Z",
        source="agent",
        priority=2,
        request_id=None,
        message_id=None,
        task_id="t1",
        run_id="r1",
        agent_id="demo",
        target="general",
        registry_key=None,
        provider_key="ollama-local",
        model_id="qwen3:4b",
        op="chat",
        status="ok",
        attempt=2,
        error_type=None,
        http_status=None,
        queue_wait_ms=150,
        ttft_ms=420,
        duration_ms=2000,
        prompt_tokens=100,
        completion_tokens=50,
        tokens_per_sec=25.0,
        batch_size=None,
        prompt_preview="hello world",
        output_preview="hi there",
        options_json='{"temperature":0.3}',
    )
    assert rec.attempt == 2
    assert rec.ts_started is not None
    assert rec.ts_queued <= rec.ts_started
    assert rec.ts_started <= rec.ts_finished


# ===== 场景 9：Lane acquire → snapshot → release 生命周期 =====


def test_lane_acquire_snapshot_release_lifecycle() -> None:
    lane = Lane("p1", LaneConfig(max_concurrency=1, queue_timeout_s=60))

    async def body() -> None:
        snap0 = lane.snapshot()
        assert snap0.queue_size == 0
        assert snap0.in_flight == []

        req = CallRequest("r1", Priority.SYSTEM, 60)
        await lane.acquire(req)
        snap1 = lane.snapshot()
        assert len(snap1.in_flight) == 1
        assert snap1.in_flight[0].req_id == "r1"
        assert snap1.waiting == []

        lane.release("r1", success=True)
        await asyncio.sleep(0.02)
        snap2 = lane.snapshot()
        assert snap2.in_flight == []

    asyncio.run(body())
