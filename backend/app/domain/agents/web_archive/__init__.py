"""P8 子包导出：web_archive（代码与配置均在本包内）。"""

from __future__ import annotations

from app.domain.agents.web_archive.agent import (
    MANIFEST,
    SPEC,
    WebArchiveAgent,
    WebArchiveInput,
    WebArchiveOutput,
    create_agent,
)

__all__ = [
    "MANIFEST",
    "SPEC",
    "WebArchiveAgent",
    "WebArchiveInput",
    "WebArchiveOutput",
    "create_agent",
]
