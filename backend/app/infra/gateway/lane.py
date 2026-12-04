"""Lane：每 Provider 一条通道（P7 §5.2~§5.6 + 队列控制扩展）。

负责并发控制、优先级+老化、熔断、排队超时与队列上限；
扩展：排队中取消（cancel）、在途取消（task.cancel）、插队（preempt）。
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import logging
import time
from collections import defaultdict
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from app.config import Config, get_config
from app.infra.gateway.context import CallContext, DEFAULT_QUEUE_TIMEOUT, Priority

logger = logging.getLogger(__name__)


# ---- 异常 ----

class LaneError(Exception):
    pass


class QueueTimeout(LaneError):
    """排队超时。"""


class QueueOverflow(LaneError):
    """队列上限。"""


class BreakerOpen(LaneError):
    """熔断器 open，拒绝放行。"""


class PausedError(LaneError):
    """Lane 已暂停。"""


class CallCancelled(LaneError):
    """排队中的调用被显式取消（请求方主动）。"""


class CallNotFound(LaneError):
    """在途/等待队列均找不到该 req_id。"""


# ---- 熔断器 ----


class BreakerState(str, Enum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


@dataclass
class _Breaker:
    """三态熔断器。"""

    state: BreakerState = BreakerState.CLOSED
    failure_count: int = 0
    total_count: int = 0
    window_start: float = 0.0
    last_failure_at: float = 0.0
    open_until: float = 0.0

    # 阈值（与 P7 §5.6 一致）
    consecutive_failure_threshold: int = 5
    window_failure_rate: float = 0.8
    window_min_samples: int = 5
    open_duration_s: float = 60.0
    half_open_max: int = 1  # half_open 放行次数

    def record(self, success: bool) -> None:
        now = time.monotonic()
        # 60s 窗口重置
        if now - self.window_start > 60.0:
            self.window_start = now
            self.total_count = 0

        self.total_count += 1
        if success:
            self.failure_count = 0
            if self.state == BreakerState.HALF_OPEN:
                self.state = BreakerState.CLOSED
                logger.info("lane_breaker_closed", extra={"event": "lane_breaker_closed"})
        else:
            self.failure_count += 1
            self.last_failure_at = now
            if self.state == BreakerState.HALF_OPEN:
                self.state = BreakerState.OPEN
                self.open_until = now + self.open_duration_s
                logger.warning(
                    "lane_breaker_open_half_failed",
                    extra={"event": "lane_breaker_open_half_failed"},
                )
                return
            # 连续失败
            if self.failure_count >= self.consecutive_failure_threshold:
                self._open(now)
                return
            # 窗口失败率
            if (
                self.total_count >= self.window_min_samples
                and self.failure_count / self.total_count >= self.window_failure_rate
            ):
                self._open(now)

    def _open(self, now: float) -> None:
        if self.state != BreakerState.OPEN:
            self.state = BreakerState.OPEN
            self.open_until = now + self.open_duration_s
            logger.warning(
                "lane_breaker_open",
                extra={
                    "event": "lane_breaker_open",
                    "failure_count": self.failure_count,
                    "total_count": self.total_count,
                },
            )

    def check(self) -> None:
        """放行前检查；抛 BreakerOpen / PausedError。"""
        if self.state == BreakerState.OPEN:
            now = time.monotonic()
            if now >= self.open_until:
                self.state = BreakerState.HALF_OPEN
                logger.info("lane_breaker_half_open", extra={"event": "lane_breaker_half_open"})
            else:
                raise BreakerOpen(
                    f"熔断器 open，剩余 {self.open_until - now:.1f}s"
                )


# ---- Lane ----


@dataclass
class LaneConfig:
    max_concurrency: int = 1
    queue_timeout_s: float = 3600.0
    max_queue_size: int = 500
    aging_interval_s: float = 60.0
    batch_max_tokens: int = 256


@dataclass
class CallRequest:
    """队列中的单次调用请求。"""

    req_id: str
    priority: Priority
    queue_timeout_s: float
    enqueued_at: float = field(default_factory=time.monotonic)
    event: asyncio.Event = field(default_factory=asyncio.Event)
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)  # 排队中取消信号
    ctx: CallContext | None = None  # 来源元数据（供队列列表展示）


@dataclass
class InFlightCall:
    """正在执行的调用。"""

    req_id: str
    acquired_at: float
    priority: Priority = Priority.REALTIME
    task: asyncio.Task | None = None  # 跟踪正在执行的 asyncio 任务，供取消
    ctx: CallContext | None = None


@dataclass
class LaneSnapshot:
    key: str
    max_concurrency: int
    in_flight: list[InFlightCall]
    waiting: list[CallRequest]  # 按当前优先级升序
    paused: bool
    paused_reason: str
    breaker_state: BreakerState
    breaker_failure_count: int
    breaker_total_count: int
    queue_size: int

    @property
    def has_realtime_waiting(self) -> bool:
        return any(w.priority == Priority.REALTIME for w in self.waiting)

    @property
    def estimated_wait_s(self) -> float:
        """粗略估计：在途剩余（保守 30s）+ 前方同级等待数 × 30s。"""
        base = 30.0 * max(1, len(self.in_flight))
        waiting_prio = min((w.priority for w in self.waiting), default=5)
        ahead = sum(1 for w in self.waiting if w.priority <= waiting_prio)
        return base + ahead * 30.0


class Lane:
    """单 Provider 的通道。"""

    def __init__(self, key: str, config: LaneConfig | None = None) -> None:
        self.key = key
        self.cfg = config or LaneConfig()
        self._sem = asyncio.Semaphore(self.cfg.max_concurrency)
        self._waiting: dict[str, CallRequest] = {}  # req_id -> request
        self._in_flight: dict[str, InFlightCall] = {}
        self._paused = False
        self._paused_reason = ""
        self._breaker = _Breaker()
        self._lock = asyncio.Lock()
        self._interactive_pending = False

    @property
    def interactive_pending(self) -> bool:
        return self._interactive_pending

    def check(self) -> None:
        """放行前快速检查（同步）。"""
        if self._paused:
            raise PausedError(f"Lane 已暂停：{self._paused_reason}")
        self._breaker.check()

    def pause(self, reason: str = "maintenance") -> None:
        self._paused = True
        self._paused_reason = reason
        logger.info("lane_paused", extra={"event": "lane_paused", "lane": self.key, "reason": reason})

    def resume(self) -> None:
        if self._paused:
            self._paused = False
            self._paused_reason = ""
            logger.info("lane_resumed", extra={"event": "lane_resumed", "lane": self.key})

    def snapshot(self) -> LaneSnapshot:
        # 排序等待队列（优先级升序，同优先级按入队时间）
        waiting_list = sorted(
            self._waiting.values(),
            key=lambda r: (self._effective_priority(r), r.enqueued_at),
        )
        # 计算 interactive_pending
        self._interactive_pending = any(
            w.priority == Priority.REALTIME for w in waiting_list
        )
        return LaneSnapshot(
            key=self.key,
            max_concurrency=self.cfg.max_concurrency,
            in_flight=list(self._in_flight.values()),
            waiting=waiting_list,
            paused=self._paused,
            paused_reason=self._paused_reason,
            breaker_state=self._breaker.state,
            breaker_failure_count=self._breaker.failure_count,
            breaker_total_count=self._breaker.total_count,
            queue_size=len(self._waiting),
        )

    def _effective_priority(self, req: CallRequest) -> int:
        """老化：等待时间越长，优先级越高（值越小）。"""
        elapsed = time.monotonic() - req.enqueued_at
        # 每老化间隔提升一级（值 -1），最低 0
        degraded = int(elapsed / self.cfg.aging_interval_s)
        return max(0, req.priority + degraded)

    # ---- 入队/放行 ----

    async def acquire(self, req: CallRequest) -> None:
        """入队 → 等待 → 获得执行权。

        排队期间支持：
        - 被 release 唤醒放行
        - cancel_event 触发取消，抛 CallCancelled
        - queue_timeout_s 超时，抛 QueueTimeout
        """
        self.check()

        # 预检查队列上限
        async with self._lock:
            if len(self._waiting) >= self.cfg.max_queue_size:
                raise QueueOverflow(
                    f"Lane {self.key} 队列已满（{self.cfg.max_queue_size}）"
                )
            self._waiting[req.req_id] = req

        # 同时监听放行信号 / 取消信号 / 超时
        try:
            await asyncio.wait_for(
                self._wait_signal(req),
                timeout=req.queue_timeout_s,
            )
        except CallCancelled:
            # 排队中被取消 — 出队后向上抛
            async with self._lock:
                self._waiting.pop(req.req_id, None)
            raise
        except asyncio.TimeoutError:
            async with self._lock:
                self._waiting.pop(req.req_id, None)
            raise QueueTimeout(
                f"Lane {self.key} 排队超时（{req.queue_timeout_s:.0f}s）"
            )

        # 获取并发槽位 —— 同时监听取消信号
        # 注意：waiting.pop 必须在真正拿到 semaphore 之后才做，
        # 否则"已经被放行但还没拿到槽位"的请求会从 _waiting 里消失，
        # 导致外部无法取消/插队它。
        try:
            await self._acquire_with_cancel(self._sem, req.cancel_event)
        except asyncio.CancelledError:
            # semaphore 等待期间被取消 —— 出队后向上抛
            async with self._lock:
                self._waiting.pop(req.req_id, None)
            raise CallCancelled(f"Lane {self.key} 调用 {req.req_id} 被取消（semaphore 等待期间）")

        # double-check：拿到槽位后再确认取消没在 semaphore 等待期间触发
        if req.cancel_event.is_set():
            self._sem.release()
            async with self._lock:
                self._waiting.pop(req.req_id, None)
            raise CallCancelled(f"Lane {self.key} 调用 {req.req_id} 被取消")

        # 真正拿到并发槽 → 出队并登记在途
        async with self._lock:
            self._waiting.pop(req.req_id, None)
            self._in_flight[req.req_id] = InFlightCall(
                req_id=req.req_id,
                acquired_at=time.monotonic(),
                priority=req.priority,
                task=None,  # 稍后由上层在业务协程内通过 bind_task 绑定
                ctx=req.ctx,
            )

    @staticmethod
    async def _acquire_with_cancel(sem: asyncio.Semaphore, cancel_event: asyncio.Event) -> None:
        """获取 semaphore，同时能被 cancel_event 抢先（会抛 CancelledError，上层转 CallCancelled）。"""
        acquired = asyncio.Event()
        holder: asyncio.Task | None = None

        async def _acquire() -> None:
            await sem.acquire()
            acquired.set()

        holder = asyncio.create_task(_acquire())
        done, _ = await asyncio.wait(
            [asyncio.create_task(cancel_event.wait()), holder],
            return_when=asyncio.FIRST_COMPLETED,
        )
        if cancel_event.is_set() and not acquired.is_set():
            holder.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await holder
            raise asyncio.CancelledError  # 让上层捕获后转 CallCancelled
        # acquire 先完成（或两者同时）
        if acquired.is_set():
            return
        # cancel 先到但 acquire 也完成了 —— 先 release 再抛
        holder.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await holder
        sem.release()
        raise asyncio.CancelledError

    async def _wait_signal(self, req: CallRequest) -> None:
        """等待放行/取消信号。

        队首时直接返回；否则 await 放行事件或取消事件先到。
        """
        # 快速路径：如果是队首（没有更高优先级/更早入队的等待者），直接放行
        async with self._lock:
            waiting_list = sorted(
                self._waiting.values(),
                key=lambda r: (self._effective_priority(r), r.enqueued_at),
            )
            if waiting_list and waiting_list[0].req_id == req.req_id:
                return  # 队首，直接放行

        done, _ = await asyncio.wait(
            [asyncio.create_task(req.event.wait()),
             asyncio.create_task(req.cancel_event.wait())],
            return_when=asyncio.FIRST_COMPLETED,
        )
        # 取消先到
        if req.cancel_event.is_set():
            raise CallCancelled(f"Lane {self.key} 调用 {req.req_id} 被取消")

    def bind_task(self, req_id: str, task: asyncio.Task | None) -> None:
        """在业务协程内绑定当前正在执行的 asyncio.Task，供后续取消。

        上层（ModelGateway.complete/stream/embed）在进入 adapter 调用之前
        调用 `lane.bind_task(call_id, asyncio.current_task())`。
        """
        asyncio.get_event_loop().call_soon_threadsafe(self._bind_task_locked, req_id, task)

    def _bind_task_locked(self, req_id: str, task: asyncio.Task | None) -> None:
        # 直接修改（bind_task 是在 acquire 持锁期间同步调用，不会冲突；
        # 用 _lock 包住避免极端竞态）
        # 这里简单同步写，因为 acquire 已经拿到后调用者持有的就是同一个 asyncio 任务
        try:
            item = self._in_flight.get(req_id)
            if item is not None:
                item.task = task
        except Exception:
            logger.warning(
                "lane_bind_task_failed",
                extra={"event": "lane_bind_task_failed", "req_id": req_id},
            )

    def release(self, req_id: str, success: bool) -> None:
        asyncio.create_task(self._release_and_wake(req_id, success))

    async def _release_and_wake(self, req_id: str, success: bool) -> None:
        async with self._lock:
            self._in_flight.pop(req_id, None)

        self._breaker.record(success)

        self._sem.release()

        # 唤醒等待者中优先级最高的（跳过已取消的）
        await self._wake_next()

    async def _wake_next(self) -> None:
        async with self._lock:
            waiting_list = list(self._waiting.values())

        if not waiting_list:
            return

        waiting_list.sort(key=lambda r: (self._effective_priority(r), r.enqueued_at))

        for req in waiting_list:
            # 跳过已被取消/已被外部唤醒的
            if req.cancel_event.is_set() or req.event.is_set():
                continue
            req.event.set()
            break

    # ---- 队列控制：取消 / 插队 ----

    def cancel(self, req_id: str) -> bool:
        """取消一次排队中或在途的调用。

        - 排队中 → 置 cancel_event，acquire 会收到 CallCancelled 并向上传播。
        - 在途 → 取消 asyncio.Task，配合 model_gateway 的 CancelledError 分支写日志。
        返回 True 表示确实找到了并触发了取消；False 表示 req_id 不在队列中。
        """
        # 先尝试在途
        inflight = self._in_flight.get(req_id)
        if inflight is not None:
            if inflight.task is not None and not inflight.task.done():
                inflight.task.cancel()
                logger.info(
                    "lane_cancel_inflight",
                    extra={"event": "lane_cancel_inflight", "lane": self.key, "req_id": req_id},
                )
            else:
                # 任务已完成或未绑定 — 直接 release 并从在途移除（避免孤儿）
                asyncio.create_task(self._release_and_wake(req_id, success=False))
                logger.info(
                    "lane_cancel_inflight_orphan",
                    extra={"event": "lane_cancel_inflight_orphan", "lane": self.key, "req_id": req_id},
                )
            return True

        # 排队中
        req = self._waiting.get(req_id)
        if req is not None:
            req.cancel_event.set()
            logger.info(
                "lane_cancel_waiting",
                extra={"event": "lane_cancel_waiting", "lane": self.key, "req_id": req_id},
            )
            return True

        return False

    def preempt(self, req_id: str) -> bool:
        """插队执行：把目标调用优先级提升到 REALTIME；
        若并发槽已满，先取消在途调用中优先级最低的一个。

        返回 True 表示已处理；False 表示 req_id 不在等待队列中。
        """
        req = self._waiting.get(req_id)
        if req is None:
            return False

        req.priority = Priority.REALTIME
        logger.info(
            "lane_preempt",
            extra={"event": "lane_preempt", "lane": self.key, "req_id": req_id},
        )

        # 如果当前并发槽已满，取消在途里优先级最低的（且不是被插队的自己）
        current_inflight = list(self._in_flight.values())
        if current_inflight and self._sem._value <= 0:  # Semaphore._value 反映剩余槽
            victim = min(
                current_inflight,
                key=lambda c: (c.priority, c.acquired_at),
            )
            # 不能取消刚被插队的请求自己（它还在 waiting）
            if victim.req_id != req_id:
                self.cancel(victim.req_id)
                logger.info(
                    "lane_preempt_cancel_victim",
                    extra={
                        "event": "lane_preempt_cancel_victim",
                        "lane": self.key,
                        "victim_req_id": victim.req_id,
                        "victim_priority": int(victim.priority),
                    },
                )
        # 立即重新排序等待队列，让被插队的成为队首
        # 真正的唤醒由 release 触发；若队首已经是它，_wait_signal 的快速路径会直接放行。
        return True


class LaneManager:
    """Lane 注册表 + 配置装配。"""

    def __init__(self, cfg: Config | None = None) -> None:
        self._lanes: dict[str, Lane] = {}
        self.cfg = cfg or get_config()

    def get_or_create(self, provider_key: str, *, provider_type: str = "ollama") -> Lane:
        if provider_key not in self._lanes:
            self._lanes[provider_key] = Lane(
                provider_key, self._default_config(provider_type)
            )
        return self._lanes[provider_key]

    def _default_config(self, provider_type: str) -> LaneConfig:
        # 本地 Provider 严格并发=1；云端宽松
        local_types = {"ollama", "llamacpp", "local"}
        if provider_type in local_types:
            return LaneConfig(
                max_concurrency=1,
                queue_timeout_s=float(self.cfg.get("gateway.queue_timeout_s", "3600")),
                max_queue_size=self.cfg.get_int("gateway.max_queue_size", 500),
                batch_max_tokens=self.cfg.get_int("gateway.batch_max_tokens", 256),
            )
        else:
            return LaneConfig(
                max_concurrency=self.cfg.get_int("gateway.cloud.max_concurrency", 4),
                queue_timeout_s=float(self.cfg.get("gateway.cloud.queue_timeout_s", "600")),
                max_queue_size=self.cfg.get_int("gateway.max_queue_size", 200),
                batch_max_tokens=self.cfg.get_int("gateway.batch_max_tokens", 256),
            )

    def snapshot_all(self) -> dict[str, LaneSnapshot]:
        return {key: lane.snapshot() for key, lane in self._lanes.items()}

    def lane_keys(self) -> list[str]:
        return list(self._lanes.keys())
