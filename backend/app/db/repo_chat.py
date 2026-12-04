"""Chat 会话/消息仓储函数。

从 repo.py 拆出，保持函数签名和行为完全一致。
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import delete, select, text

from app.db.base import utcnow_iso
from app.db.models import ChatMessage, ChatSession, EventRecord
from app.db.repo_utils import json_dumps, new_id
from app.db.session import get_session_factory


async def create_chat_session(title: str) -> ChatSession:
    now = utcnow_iso()
    row = ChatSession(id=new_id(), title=title, message_count=0, created_at=now, updated_at=now)
    async with get_session_factory()() as session:
        session.add(row)
        await session.commit()
    return row


async def get_chat_session(session_id: str) -> ChatSession | None:
    async with get_session_factory()() as session:
        return await session.get(ChatSession, session_id)


async def list_chat_sessions(limit: int = 50) -> list[ChatSession]:
    """按更新时间倒序列出会话（最近活跃的在前）。"""
    async with get_session_factory()() as session:
        result = await session.execute(
            select(ChatSession).order_by(ChatSession.updated_at.desc()).limit(limit)
        )
        return list(result.scalars())


async def bump_chat_session(session_id: str, delta: int = 1) -> None:
    async with get_session_factory()() as session:
        row = await session.get(ChatSession, session_id)
        if row is None:
            return
        row.message_count = max(row.message_count + delta, 0)
        row.updated_at = utcnow_iso()
        await session.commit()


async def rename_chat_session(session_id: str, title: str) -> None:
    async with get_session_factory()() as session:
        row = await session.get(ChatSession, session_id)
        if row is None:
            return
        row.title = title
        row.updated_at = utcnow_iso()
        await session.commit()


async def delete_chat_session(session_id: str) -> None:
    """删除会话及其消息、消息级事件记录（同一事务内完成）。"""
    async with get_session_factory()() as session:
        message_ids = select(ChatMessage.id).where(ChatMessage.session_id == session_id)
        await session.execute(
            delete(EventRecord).where(
                EventRecord.scope == "message", EventRecord.scope_id.in_(message_ids)
            )
        )
        await session.execute(delete(ChatMessage).where(ChatMessage.session_id == session_id))
        await session.execute(delete(ChatSession).where(ChatSession.id == session_id))
        await session.commit()


async def create_chat_message(
    *,
    session_id: str,
    role: str,
    content: str,
    request_id: str,
    status: str,
    search_mode: str = "none",
    citations: list[dict] | None = None,
) -> ChatMessage:
    row = ChatMessage(
        id=new_id(),
        session_id=session_id,
        role=role,
        content=content,
        search_mode=search_mode,
        status=status,
        citations=json_dumps(citations or []),
        request_id=request_id,
        created_at=utcnow_iso(),
    )
    async with get_session_factory()() as session:
        session.add(row)
        await session.commit()
    return row


async def get_chat_message(message_id: str) -> ChatMessage | None:
    async with get_session_factory()() as session:
        return await session.get(ChatMessage, message_id)


async def list_chat_messages(session_id: str) -> list[ChatMessage]:
    async with get_session_factory()() as session:
        result = await session.execute(
            select(ChatMessage)
            .where(ChatMessage.session_id == session_id)
            .order_by(ChatMessage.created_at.asc(), text("rowid"))
        )
        return list(result.scalars())


async def update_chat_message(message_id: str, **fields: Any) -> None:
    if "citations" in fields and not isinstance(fields["citations"], str):
        fields["citations"] = json_dumps(fields["citations"])
    async with get_session_factory()() as session:
        row = await session.get(ChatMessage, message_id)
        if row is None:
            return
        for key, value in fields.items():
            setattr(row, key, value)
        await session.commit()
