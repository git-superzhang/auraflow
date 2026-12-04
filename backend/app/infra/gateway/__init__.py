"""网关前置处理包（P7 §5）。

按 Provider 一条 Lane，负责排队、优先级、熔断、调用日志。
"""

from app.infra.gateway.context import (
    CallContext,
    CallRecord,
    CallSource,
    Priority,
    DEFAULT_QUEUE_TIMEOUT,
    get_current_context,
    set_current_context,
    clear_current_context,
    use_call_context,
)
from app.infra.gateway.lane import (
    BreakerOpen,
    CallRequest,
    Lane,
    LaneConfig,
    LaneManager,
    LaneSnapshot,
    PausedError,
    QueueOverflow,
    QueueTimeout,
)

# CallRecorder 从 recorder.py 导入（recorder.py 内部延迟导入 repo 避免循环）
from app.infra.gateway.recorder import CallRecorder

__all__ = [
    # context
    "CallContext",
    "CallRecord",
    "CallSource",
    "Priority",
    "DEFAULT_QUEUE_TIMEOUT",
    "get_current_context",
    "set_current_context",
    "clear_current_context",
    "use_call_context",
    # lane
    "BreakerOpen",
    "CallRequest",
    "Lane",
    "LaneConfig",
    "LaneManager",
    "LaneSnapshot",
    "PausedError",
    "QueueOverflow",
    "QueueTimeout",
    # recorder
    "CallRecorder",
]
