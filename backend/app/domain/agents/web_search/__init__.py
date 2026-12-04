"""P8 子包导出：web_search（代码与配置均在本包内）。"""

from __future__ import annotations

from app.domain.agents.web_search.agent import (
    MANIFEST,
    SPEC,
    WebSearchAgent,
    WebSearchInput,
    WebSearchOutput,
    create_agent,
)

__all__ = [
    "MANIFEST",
    "SPEC",
    "WebSearchAgent",
    "WebSearchInput",
    "WebSearchOutput",
    "create_agent",
]
