"""SSE 输出工具（docs/04-接口/API.md §9、§10）。"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

from app.db import repo
from app.db.repo import json_loads

_TERMINAL_EVENTS = {"run_completed", "error"}


def format_sse(event_type: str, seq: int, payload: dict[str, Any]) -> str:
    """按 SSE 协议格式化：event + id + data（data 为单行 JSON）。"""
    return (
        f"event: {event_type}\n"
        f"id: {seq}\n"
        f"data: {repo.json_dumps(payload)}\n\n"
    )


async def stream_scope_events(
    emitter: Any,
    scope: str,
    scope_id: str,
    *,
    after_seq: int = 0,
    is_terminal: Callable[[], Awaitable[bool]] | None = None,
    idle_timeout: float = 1.0,
) -> AsyncIterator[str]:
    """回放 + 跟随 scope 事件；终态事件或 scope 终态后关闭。"""
    seq = after_seq
    while True:
        records = await repo.list_event_records(scope, scope_id, after_seq=seq)
        terminal = False
        for record in records:
            seq = record.seq
            yield format_sse(record.event_type, record.seq, json_loads(record.payload, {}))
            if record.event_type in _TERMINAL_EVENTS:
                terminal = True
        if terminal:
            return

        if is_terminal is not None and await is_terminal():
            # 终态已落库，再确认无新事件后关闭
            if not await repo.list_event_records(scope, scope_id, after_seq=seq):
                return
            continue

        await emitter.wait(scope, scope_id, timeout=idle_timeout)
