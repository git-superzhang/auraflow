"""结构化 JSON 日志（字段见 docs/06-运维/监控告警.md §2.1）。

约定：业务日志通过 logging.getLogger(__name__) 输出，附加字段用 extra 传入，
例如 logger.info("model_called", extra={"event": "model_called", "model": "qwen3:4b"})。
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone

# 结构化字段白名单（未传入时输出 null）
STRUCTURED_FIELDS = (
    "request_id",
    "task_id",
    "run_id",
    "step_id",
    "agent",
    "model",
    "backend",
    "event",
    "error_type",
)


class JsonFormatter(logging.Formatter):
    """把 LogRecord 渲染为单行 JSON。"""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z",
            "level": record.levelname,
        }
        for field in STRUCTURED_FIELDS:
            payload[field] = getattr(record, field, None)
        payload["message"] = record.getMessage()
        if record.exc_info:
            payload["exc_info"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def setup_logging(level: str = "INFO", fmt: str = "json") -> None:
    """初始化根日志器：JSON（默认）或纯文本。重复调用安全。"""
    handler = logging.StreamHandler(sys.stdout)
    if fmt == "json":
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
        )

    root = logging.getLogger()
    for existing in list(root.handlers):
        root.removeHandler(existing)
    root.addHandler(handler)
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
