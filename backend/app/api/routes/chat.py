"""Chat 路由（docs/04-接口/API.md §5）。"""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse

from app.api.deps import get_chat_service, get_request_id, require_user
from app.api.errors import ApiError
from app.api.sse import stream_scope_events
from app.db import repo
from app.schemas.chat import (
    ChatMessageDetail,
    ChatMessageRequest,
    ChatMessageResponse,
    ChatSessionCreate,
    ChatSessionResponse,
    ChatSessionSummary,
)

router = APIRouter(prefix="/api/chat", tags=["chat"])

_TERMINAL_MESSAGE = {"completed", "failed", "cancelled"}


def _loads(value: str, default: object) -> object:
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


@router.post("/sessions", response_model=ChatSessionResponse, status_code=201)
async def create_session(
    body: ChatSessionCreate | None = None,
    service=Depends(get_chat_service),
    _user: dict = Depends(require_user),
) -> dict:
    """创建对话会话（可空体）。"""
    return await service.create_session(body.title if body else "新对话")


@router.get("/sessions", response_model=list[ChatSessionSummary])
async def list_sessions(
    limit: int = Query(default=50, ge=1, le=200),
    _user: dict = Depends(require_user),
) -> list[dict]:
    """会话列表：按更新时间倒序，最近活跃的在前。"""
    sessions = await repo.list_chat_sessions(limit)
    return [
        {
            "id": session.id,
            "title": session.title,
            "message_count": session.message_count,
            "created_at": session.created_at,
            "updated_at": session.updated_at,
        }
        for session in sessions
    ]


@router.post(
    "/sessions/{session_id}/messages",
    response_model=ChatMessageResponse,
    status_code=201,
)
async def create_message(
    session_id: str,
    body: ChatMessageRequest,
    request: Request,
    service=Depends(get_chat_service),
    _user: dict = Depends(require_user),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> JSONResponse:
    """提交消息（幂等）；随后通过 SSE 端点订阅流式事件。"""
    result, created = await service.submit_message(
        session_id,
        body.content,
        body.search_mode,
        get_request_id(request),
        idempotency_key=idempotency_key,
    )
    return JSONResponse(result, status_code=201 if created else 200)


@router.delete("/sessions/{session_id}")
async def delete_session(
    session_id: str,
    service=Depends(get_chat_service),
    _user: dict = Depends(require_user),
) -> dict:
    """删除会话，并同步清空其消息与事件记录。"""
    await service.delete_session(session_id)
    return {"deleted": True, "session_id": session_id}


@router.get("/sessions/{session_id}/messages", response_model=list[ChatMessageDetail])
async def list_messages(
    session_id: str,
    _user: dict = Depends(require_user),
) -> list[dict]:
    """会话消息列表：按创建顺序返回，用于切换历史会话。"""
    session = await repo.get_chat_session(session_id)
    if session is None:
        raise ApiError("not_found", message="会话不存在")

    return [
        {
            "id": message.id,
            "role": message.role,
            "content": message.content,
            "status": message.status,
            "model": message.model,
            "search_mode": message.search_mode,
            "citations": _loads(message.citations, []),
            "prompt_tokens": message.prompt_tokens,
            "completion_tokens": message.completion_tokens,
            "created_at": message.created_at,
        }
        for message in await repo.list_chat_messages(session_id)
    ]


@router.get("/sessions/{session_id}/debug")
async def session_debug(
    session_id: str,
    _user: dict = Depends(require_user),
) -> dict:
    """会话调试日志：按消息返回完整执行事件（调试页的原始数据）。"""
    session = await repo.get_chat_session(session_id)
    if session is None:
        raise ApiError("not_found", message="会话不存在")

    entries = []
    for message in await repo.list_chat_messages(session_id):
        records = await repo.list_event_records("message", message.id)
        entries.append(
            {
                "message": {
                    "id": message.id,
                    "role": message.role,
                    "content": message.content,
                    "status": message.status,
                    "model": message.model,
                    "search_mode": message.search_mode,
                    "created_at": message.created_at,
                    "prompt_tokens": message.prompt_tokens,
                    "completion_tokens": message.completion_tokens,
                    "citations": _loads(message.citations, []),
                },
                "events": [
                    {
                        "seq": record.seq,
                        "ts": record.created_at,
                        "event": record.event_type,
                        "payload": _loads(record.payload, {}),
                    }
                    for record in records
                ],
            }
        )

    return {
        "session": {
            "id": session.id,
            "title": session.title,
            "created_at": session.created_at,
            "updated_at": session.updated_at,
        },
        "entries": entries,
    }


@router.get("/messages/{message_id}/events")
async def message_events(
    message_id: str,
    service=Depends(get_chat_service),
    _user: dict = Depends(require_user),
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
) -> StreamingResponse:
    """SSE 事件流；支持 Last-Event-ID 断线重放。"""
    message = await repo.get_chat_message(message_id)
    if message is None:
        raise ApiError("not_found", message="消息不存在")

    async def is_terminal() -> bool:
        latest = await repo.get_chat_message(message_id)
        return latest is not None and latest.status in _TERMINAL_MESSAGE

    after_seq = 0
    if last_event_id:
        try:
            after_seq = max(int(last_event_id), 0)
        except ValueError:
            after_seq = 0

    generator = stream_scope_events(
        service.emitter,
        "message",
        message_id,
        after_seq=after_seq,
        is_terminal=is_terminal,
    )
    return StreamingResponse(
        generator,
        media_type="text/event-stream",
        headers={
            "X-Event-Protocol-Version": "1.0",
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
        },
    )
