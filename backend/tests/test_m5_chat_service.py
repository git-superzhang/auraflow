"""M5 验收：ChatService 端到端（落库/幂等/事件）与 SSE 9 事件 + seq。"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Sequence
from typing import Any

from app.api.errors import ApiError
from app.api.sse import stream_scope_events
from app.db import repo
from app.infra.event_emitter import DbEventEmitter
from app.infra.model_types import Message, TokenDelta
from app.infra.search import SearchResult
from app.schemas.router import RouteResult
from app.services.chat import ChatService


def run(coro: Any) -> Any:
    return asyncio.run(coro)


class FakeGateway:
    async def complete_json(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("search_mode=none 不应调用 Router")

    async def stream(
        self,
        profile: str,
        messages: Sequence[Message],
        *,
        timeout_s: float = 60.0,
        **kwargs: Any,
    ) -> AsyncIterator[TokenDelta]:
        for delta in ("你好", "世界"):
            yield TokenDelta(delta=delta)
        yield TokenDelta(delta="", done=True)

    async def complete(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("未使用")

    async def ensure_loaded(self, profile: str) -> None:
        return None

    async def unload(self, profile: str) -> None:
        return None

    def token_stats(self) -> dict[str, int]:
        return {"prompt": 0, "completion": 0, "total": 0}

    async def aclose(self) -> None:
        return None


class FakeSearch:
    async def search(self, queries: list[str], *, limit: int = 5) -> list[SearchResult]:
        return []

    async def aclose(self) -> None:
        return None


class FakeEmbed:
    async def embed(self, texts: list[str], *, model: str | None = None) -> list[list[float]]:
        return [[1.0, 0.0] for _ in texts]


class _NoopRouter:
    """默认用例只走 search_mode=none，不应触达公共路由。"""

    async def route(
        self, state: str, *, include_trace: bool = True, task: str | None = None
    ) -> Any:
        raise AssertionError("本用例不应调用公共路由")


def build_service() -> ChatService:
    return ChatService(
        gateway=FakeGateway(),  # type: ignore[arg-type]
        search_service=FakeSearch(),
        embedding_service=FakeEmbed(),
        emitter=DbEventEmitter(),
        checkpoint_store=None,
        router_service=_NoopRouter(),
    )


async def wait_status(message_id: str, timeout: float = 3.0) -> Any:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        message = await repo.get_chat_message(message_id)
        if message is not None and message.status in {"completed", "failed", "cancelled"}:
            return message
        await asyncio.sleep(0.02)
    raise AssertionError("等待消息完成超时")


def test_chat_service_persists_message_and_events(temp_db: None) -> None:
    async def scenario() -> None:
        service = build_service()
        session = await service.create_session("新对话")
        result, created = await service.submit_message(
            session["id"], "帮我翻译成英文", "none", "req-1"
        )
        assert created is True
        message = await wait_status(result["message_id"])

        assert message.status == "completed"
        assert message.content == "你好世界"
        assert message.search_mode == "none"
        assert message.model == "qwen3-4b"  # 对话统一模型 chat（默认 = general）

        events = await repo.list_event_records("message", result["message_id"])
        event_types = [event.event_type for event in events]
        assert event_types[0] == "debug"
        assert [t for t in event_types if t != "debug"] == [
            "message_delta",
            "message_delta",
            "run_completed",
        ]
        assert [event.seq for event in events] == list(range(1, len(events) + 1))
        last = json.loads(events[-1].payload)
        assert last["search_mode"] == "none"
        assert last["seq"] == len(events)

        refreshed = await repo.get_chat_session(session["id"])
        assert refreshed.message_count == 2

    run(scenario())


def test_chat_idempotency_returns_first_result(temp_db: None) -> None:
    async def scenario() -> None:
        service = build_service()
        session = await service.create_session("幂等")
        first, created_first = await service.submit_message(
            session["id"], "帮我翻译成英文", "none", "req-2", idempotency_key="key-1"
        )
        second, created_second = await service.submit_message(
            session["id"], "帮我翻译成英文", "none", "req-2", idempotency_key="key-1"
        )
        assert created_first is True and created_second is False
        assert first["message_id"] == second["message_id"]

        try:
            await service.submit_message(
                session["id"], "不同内容", "none", "req-3", idempotency_key="key-1"
            )
        except ApiError as exc:
            assert exc.code == "idempotency_conflict"
        else:  # pragma: no cover
            raise AssertionError("同 key 不同请求体必须冲突")

        await wait_status(first["message_id"])
        refreshed = await repo.get_chat_session(session["id"])
        assert refreshed.message_count == 2  # 幂等未重复写入

    run(scenario())


def test_chat_service_uses_injected_router(temp_db: None) -> None:
    """聊天必须复用公共路由实例（含向量层），并以 task=general_chat 调用。"""

    class FakeRouter:
        def __init__(self) -> None:
            self.calls: list[tuple[str, str | None]] = []

        async def route(
            self, state: str, *, include_trace: bool = True, task: str | None = None
        ) -> RouteResult:
            self.calls.append((state, task))
            result = RouteResult(
                intent="chat",
                confidence=0.9,
                probabilities={},
                fallback=False,
                source="d1router",
                model="d1router:latest",
                low_confidence=False,
                elapsed_ms=1,
            )
            return result

    async def scenario() -> None:
        shared = FakeRouter()
        service = ChatService(
            gateway=FakeGateway(),  # type: ignore[arg-type]
            search_service=FakeSearch(),
            embedding_service=FakeEmbed(),
            emitter=DbEventEmitter(),
            checkpoint_store=None,
            router_service=shared,
        )
        assert service._deps.router_service is shared

        session = await service.create_session("路由")
        result, _ = await service.submit_message(
            session["id"], "上海有什么好玩的", "auto", "req-router"
        )
        message = await wait_status(result["message_id"])
        assert message.status == "completed"
        assert shared.calls == [("上海有什么好玩的", "general_chat")]

    run(scenario())


def test_sse_replay_supports_nine_event_types_and_seq(temp_db: None) -> None:
    async def scenario() -> None:
        emitter = DbEventEmitter()
        event_types = [
            ("message_delta", {"delta": "x"}),
            ("run_started", {"run_id": "r1"}),
            ("step_started", {"run_id": "r1", "step_name": "s", "order": 1}),
            ("step_progress", {"run_id": "r1", "step_name": "s", "progress": 0.5}),
            ("tool_called", {"run_id": "r1", "tool": "search", "args": {}}),
            ("artifact_created", {"run_id": "r1", "artifact_id": "a1", "kind": "answer"}),
            ("warning", {"code": "w", "message": "warn"}),
            ("error", {"code": "e", "message": "err"}),
            ("run_completed", {"run_id": "r1", "status": "succeeded", "result": {}}),
        ]
        for event_type, payload in event_types:
            await emitter.emit("message", "m1", event_type, payload)

        # 断线重放：从 seq=3 之后开始
        chunks = []
        async for chunk in stream_scope_events(
            emitter,
            "message",
            "m1",
            after_seq=3,
            is_terminal=lambda: asyncio.sleep(0, result=False),
        ):
            chunks.append(chunk)

        text = "".join(chunks)
        assert text.startswith("event: step_progress\nid: 4\n")
        for name in ("step_progress", "tool_called", "artifact_created", "warning", "error", "run_completed"):
            assert f"event: {name}\n" in text
        assert "event: message_delta" not in text  # 已消费不复放

        first = chunks[0].strip().splitlines()
        data = json.loads(first[-1].removeprefix("data: "))
        assert first[1] == "id: 4"
        assert data["seq"] == 4

    run(scenario())
