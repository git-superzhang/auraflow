"""P8 子包导出：document（代码与配置均在本包内）。"""

from __future__ import annotations

from app.domain.agents.document.agent import (
    MANIFEST,
    SPEC,
    DocumentAgent,
    DocumentInput,
    DocumentOutput,
    TagOutput,
    create_agent,
)

__all__ = [
    "MANIFEST",
    "SPEC",
    "DocumentAgent",
    "DocumentInput",
    "DocumentOutput",
    "TagOutput",
    "create_agent",
]
