"""P8 子包导出：prompt_lab（代码与配置均在本包内）。"""

from __future__ import annotations

from app.domain.agents.prompt_lab.agent import (
    MANIFEST,
    SPEC,
    PromptLabAgent,
    PromptLabInput,
    PromptLabOutput,
    create_agent,
)

__all__ = [
    "MANIFEST",
    "SPEC",
    "PromptLabAgent",
    "PromptLabInput",
    "PromptLabOutput",
    "create_agent",
]
