"""P8 子包导出：batch_label（代码与配置均在本包内）。"""

from __future__ import annotations

from app.domain.agents.batch_label.agent import (
    MANIFEST,
    SPEC,
    BatchLabelAgent,
    BatchLabelInput,
    BatchLabelOutput,
    create_agent,
)

__all__ = [
    "MANIFEST",
    "SPEC",
    "BatchLabelAgent",
    "BatchLabelInput",
    "BatchLabelOutput",
    "create_agent",
]
