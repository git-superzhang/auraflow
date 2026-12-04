"""general_chat 子包导出（P8）。"""

from __future__ import annotations

from app.domain.agents.general_chat.agent import (
    MANIFEST,
    PLACEHOLDER,
    ChatInput,
    ChatOutput,
    GeneralChatAgent,
    create_agent,
)

__all__ = [
    "MANIFEST",
    "PLACEHOLDER",
    "ChatInput",
    "ChatOutput",
    "GeneralChatAgent",
    "create_agent",
]
