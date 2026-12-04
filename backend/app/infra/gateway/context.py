"""网关调用上下文 + CallRecord 数据结构。

contextvars 自动随 asyncio 任务传播；Agent 代码无需感知。
CallRecord 由 CallRecorder 写 model_call_log 使用。
"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any


class Priority(IntEnum):
    """五级优先级（值越小越高）。"""

    REALTIME = 0  # 聊天交互
    API = 1       # 公开网关
    SYSTEM = 2    # 向量层、路由探活
    BATCH = 3     # 后台批处理
    IDLE = 4      # 低峰窗口


class CallSource(str):
    """发起方来源。"""

    CHAT = "chat"
    API = "api"
    AGENT = "agent"
    SYSTEM = "system"
    PUBLIC = "public"
    # 检测/检活/基准测试等内部探查调用：不是真实业务调用，
    # CallRecorder 不会持久化，日志查询也不会返回。
    PROBE = "probe"


# 各优先级的默认排队超时（秒）—— P7 §5.3
DEFAULT_QUEUE_TIMEOUT: dict[Priority, float] = {
    Priority.REALTIME: 120.0,
    Priority.API: 300.0,
    Priority.SYSTEM: 600.0,
    Priority.BATCH: 3600.0,
    Priority.IDLE: 7200.0,
}


@dataclass
class CallContext:
    """单次模型调用的上下文元数据。"""

    call_id: str
    source: str = CallSource.SYSTEM
    priority: Priority = Priority.SYSTEM
    task_id: str | None = None
    run_id: str | None = None
    agent_id: str | None = None
    message_id: str | None = None
    request_id: str | None = None
    api_key_id: str | None = None
    subject: str | None = None
    model_overrides: dict[str, str] = field(default_factory=dict)
    started_queue_at: float = 0.0  # 入队时间戳（monotonic）


_current: ContextVar[CallContext | None] = ContextVar("auraflow_call_ctx", default=None)


def get_current_context() -> CallContext | None:
    return _current.get()


def set_current_context(ctx: CallContext | None) -> None:
    _current.set(ctx)


def clear_current_context() -> None:
    _current.set(None)


@contextmanager
def use_call_context(ctx: CallContext) -> Iterator[CallContext]:
    """在作用域内临时替换调用上下文，退出时恢复原上下文。"""
    token = _current.set(ctx)
    try:
        yield ctx
    finally:
        _current.reset(token)


# ---- CallRecord（与 ModelCallLog ORM 表字段 1:1 对应） ----


@dataclass
class CallRecord:
    """单次模型调用的完整摘要。"""

    call_id: str
    ts_queued: str
    ts_started: str | None
    ts_finished: str | None
    source: str
    priority: int
    request_id: str | None
    message_id: str | None
    task_id: str | None
    run_id: str | None
    agent_id: str | None
    target: str
    registry_key: str | None
    provider_key: str
    model_id: str | None
    op: str
    status: str
    attempt: int
    error_type: str | None
    http_status: int | None
    queue_wait_ms: int
    ttft_ms: int | None
    duration_ms: int | None
    prompt_tokens: int
    completion_tokens: int
    tokens_per_sec: float | None
    batch_size: int | None
    prompt_preview: str
    output_preview: str
    options_json: str
    detail_ref: str | None = None
    api_key_id: str | None = None
    subject: str | None = None
    estimated: bool = False
    cost_amount: float = 0.0
