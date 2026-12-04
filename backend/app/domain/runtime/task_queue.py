"""内存优先级任务队列（docs/03-模块/任务运行时.md §3、§4；P8 §7.3）。

出队顺序：`(tier_weight, priority, enqueue_seq)` 升序；interactive 最高。
Task 的 `queued` 状态由 TaskService 落库，本类只维护进程内队列。

P8 新增队列可视化与插队能力：
- snapshot()：按出队顺序返回队列条目快照（含等待位次）。
- jump()：把排队任务提升到同 tier 队首（priority = 同 tier 最小值 - 1）。
- remove()：任务取消/重排时从队列摘除，避免快照出现幽灵条目。
"""

from __future__ import annotations

import heapq
import itertools
import time
from collections.abc import Mapping
from typing import Any

from app.config import get_config

# 队列条目：(tier_weight, priority, monotonic入队时间, 入队序号, task_id)
_Entry = tuple[int, int, float, int, str]


class TaskQueue:
    """自管理 heapq 优先队列（支持快照 / 插队 / 摘除）。"""

    def __init__(self, weights: Mapping[str, int] | None = None) -> None:
        cfg = get_config()
        self._weights: dict[str, int] = dict(
            weights
            or {
                "interactive": cfg.get_int("task.queue.interactive_weight", 0),
                "background": cfg.get_int("task.queue.background_weight", 1),
                "scheduled": cfg.get_int("task.queue.scheduled_weight", 2),
            }
        )
        self._heap: list[_Entry] = []
        self._counter = itertools.count()
        self._tiers: dict[str, str] = {}
        # task_id -> 真实入队墙钟时间（仅用于展示，排序仍用 monotonic）
        self._queued_at: dict[str, float] = {}
        self._task_ids: set[str] = set()

    async def enqueue(self, task_id: str, tier: str, priority: int = 0) -> None:
        if tier not in self._weights:
            raise ValueError(f"未知队列层级: {tier}")
        # 同一任务重复入队时先摘除旧条目，保证快照无重复
        self._discard(task_id)
        self._tiers[task_id] = tier
        self._queued_at[task_id] = time.time()
        self._task_ids.add(task_id)
        heapq.heappush(
            self._heap,
            (self._weights[tier], priority, time.monotonic(), next(self._counter), task_id),
        )

    async def dequeue(self) -> str | None:
        if not self._heap:
            return None
        _, _, _, _, task_id = heapq.heappop(self._heap)
        self._task_ids.discard(task_id)
        self._tiers.pop(task_id, None)
        self._queued_at.pop(task_id, None)
        return task_id

    async def requeue(self, task_id: str, tier: str) -> None:
        await self.enqueue(task_id, tier)

    async def size(self, tier: str | None = None) -> int:
        if tier is None:
            return len(self._heap)
        return sum(1 for value in self._tiers.values() if value == tier)

    # ---- P8：快照 / 插队 / 摘除 ----

    def snapshot(self) -> list[dict[str, Any]]:
        """按出队顺序返回排队条目（仅内存队列中的任务）。"""
        ordered = sorted(self._heap)
        items: list[dict[str, Any]] = []
        for index, (weight, priority, _, _, task_id) in enumerate(ordered):
            tier = self._tiers.get(task_id, "")
            queued_at = self._queued_at.get(task_id)
            items.append(
                {
                    "position": index + 1,
                    "task_id": task_id,
                    "tier": tier,
                    "priority": priority,
                    "enqueued_at": queued_at,
                    "waiting_s": round(max(time.time() - queued_at, 0.0), 1)
                    if queued_at
                    else None,
                }
            )
        return items

    async def jump(self, task_id: str) -> int | None:
        """插队：提升到同 tier 队首。返回新 priority；任务不在队列返回 None。"""
        if task_id not in self._task_ids:
            return None
        tier = self._tiers.get(task_id, "background")
        tier_weight = self._weights[tier]
        same_tier = [p for (w, p, _, _, _) in self._heap if w == tier_weight]
        new_priority = (min(same_tier) - 1) if same_tier else -1
        entry = next(e for e in self._heap if e[4] == task_id)
        self._heap.remove(entry)
        heapq.heappush(
            self._heap,
            (tier_weight, new_priority, entry[2], entry[3], task_id),
        )
        return new_priority

    async def remove(self, task_id: str) -> bool:
        """从队列摘除指定任务（取消 / 重排队列用）。"""
        return self._discard(task_id)

    def _discard(self, task_id: str) -> bool:
        if task_id not in self._task_ids:
            return False
        self._heap = [e for e in self._heap if e[4] != task_id]
        heapq.heapify(self._heap)
        self._task_ids.discard(task_id)
        self._tiers.pop(task_id, None)
        self._queued_at.pop(task_id, None)
        return True
