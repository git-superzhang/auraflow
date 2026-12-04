"""Chat 契约模型（docs/04-接口/API.md §5、docs/01-产品/术语表.md §5）。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

SearchMode = Literal["auto", "none", "force_search"]


class Citation(BaseModel):
    """正文引用（值对象，随 ChatMessage.citations JSON 存储）。"""

    index: int = Field(ge=1)
    title: str
    url: str
    source_id: int = 0
    published_at: str | None = None
    evidence_level: Literal["high", "low"] = "high"


class ChatSessionCreate(BaseModel):
    """创建会话请求；可空体。"""

    title: str = "新对话"


class ChatSessionResponse(BaseModel):
    """创建会话响应。"""

    id: str
    title: str
    message_count: int
    created_at: str


class ChatSessionSummary(BaseModel):
    """会话列表项。"""

    id: str
    title: str
    message_count: int
    created_at: str
    updated_at: str


class ChatMessageDetail(BaseModel):
    """会话消息详情（历史会话切换用）。"""

    id: str
    role: str
    content: str
    status: str
    model: str | None = None
    search_mode: str
    citations: list[Citation] = Field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    created_at: str


class ChatMessageRequest(BaseModel):
    """发送消息请求。"""

    content: str = Field(min_length=1)
    search_mode: SearchMode = "auto"


class ChatMessageResponse(BaseModel):
    """发送消息响应（提交 + 订阅分离）。"""

    message_id: str
    session_id: str
    status: str
    search_mode: str
