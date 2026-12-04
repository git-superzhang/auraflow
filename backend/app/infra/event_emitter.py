"""事件发射器（docs/04-接口/API.md §9、§10）。

写入 `event_records` 并为 SSE 等待者提供进程内唤醒；`seq` 在 scope 内单调递增，
持久化后可支持断线重放（`Last-Event-ID`）。
"""

from __future__ import annotations

import asyncio
from collections import defaultdict
from typing import Any

from sqlalchemy import func, select

from app.db.base import utcnow_iso
from app.db.models import EventRecord
from app.db.repo import json_dumps, new_id
from app.db.session import get_session_factory


class DbEventEmitter:
    """SQLite 持久化事件发射器（单进程内串行分配 seq）。"""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._waiters: dict[tuple[str, str], set[asyncio.Event]] = defaultdict(set)

    async def emit(
        self, scope: str, scope_id: str, event_type: str, payload: dict[str, Any]
    ) -> int:
        """写入事件并唤醒等待者，返回本次 seq。"""
        async with self._lock:
            async with get_session_factory()() as session:
                result = await session.execute(
                    select(func.max(EventRecord.seq)).where(
                        EventRecord.scope == scope,
                        EventRecord.scope_id == scope_id,
                    )
                )
                seq = int(result.scalar_one_or_none() or 0) + 1
                body = {**payload, "seq": seq}
                session.add(
                    EventRecord(
                        id=new_id(),
                        scope=scope,
                        scope_id=scope_id,
                        event_type=event_type,
                        seq=seq,
                        payload=json_dumps(body),
                        created_at=utcnow_iso(),
                    )
                )
                await session.commit()

        for waiter in list(self._waiters.get((scope, scope_id), ())):
            waiter.set()
        return seq

    async def wait(self, scope: str, scope_id: str, *, timeout: float = 1.0) -> None:
        """等待该 scope 的新事件（或超时）。"""
        key = (scope, scope_id)
        event = asyncio.Event()
        self._waiters[key].add(event)
        try:
            await asyncio.wait_for(event.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            pass
        finally:
            self._waiters[key].discard(event)
            if not self._waiters[key]:
                self._waiters.pop(key, None)
