"""P8 子包导出：doc_digest（代码与配置均在本包内）。"""

from __future__ import annotations

from app.domain.agents.doc_digest.agent import (
    MANIFEST,
    SPEC,
    DocDigestAgent,
    DocDigestInput,
    DocDigestOutput,
    create_agent,
)

__all__ = [
    "MANIFEST",
    "SPEC",
    "DocDigestAgent",
    "DocDigestInput",
    "DocDigestOutput",
    "create_agent",
]
