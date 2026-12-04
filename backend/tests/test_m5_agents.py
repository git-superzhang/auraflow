"""M5 验收：通用对话 Agent 快路径 / 联网路径 / 占位 / 2 轮上限。"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from typing import Any

from app.domain.agents.base import AgentDeps, RunContext
from app.domain.agents.general_chat import PLACEHOLDER, GeneralChatAgent
from app.domain.pipeline.chunk import ChunkService
from app.domain.pipeline.clean import CleanedPage
from app.domain.pipeline.fetch import RawPage
from app.domain.pipeline.retrieve import RetrievalService
from app.infra.model_types import Message, TokenDelta
from app.infra.search import SearchResult
from app.schemas.router import IntentLabel, RouterDecision


def run(coro: Any) -> Any:
    return asyncio.run(coro)


class FakeGateway:
    def __init__(self, deltas: Sequence[str] = ("你好", "世界")) -> None:
        self.deltas = list(deltas)
        self.stream_calls: list[tuple[str, list[Message]]] = []
        self.unloaded: list[str] = []
        self.complete_json_calls = 0

    async def complete_json(
        self, profile: str, messages: Sequence[Message], schema: Any, *, timeout_s: float = 60.0
    ) -> Any:
        self.complete_json_calls += 1
        return RouterDecision(
            need_search=False,
            label=IntentLabel.CHAT,
            confidence=0.9,
            reason="test",
        )

    async def stream(
        self,
        profile: str,
        messages: Sequence[Message],
        *,
        timeout_s: float = 60.0,
        **kwargs: Any,
    ) -> AsyncIterator[TokenDelta]:
        self.stream_calls.append((profile, list(messages)))
        for delta in self.deltas:
            yield TokenDelta(delta=delta)
        yield TokenDelta(delta="", done=True, prompt_tokens=3, completion_tokens=2)

    async def complete(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("fast/search 路径不应调用 complete")

    async def ensure_loaded(self, profile: str) -> None:
        return None

    async def unload(self, profile: str) -> None:
        self.unloaded.append(profile)

    def token_stats(self) -> dict[str, int]:
        return {"prompt": 0, "completion": 0, "total": 0}


class FakeSearch:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    async def search(self, queries: list[str], *, limit: int = 5) -> list[SearchResult]:
        self.calls.append(list(queries))
        return [
            SearchResult(title="来源一", url="https://a.example", snippet="摘要一"),
            SearchResult(title="来源二", url="https://b.example", snippet="摘要二"),
        ]


class FakeFetch:
    async def fetch(self, urls: list[str], **kwargs: Any) -> list[RawPage]:
        return [RawPage(url=url, html="<html><body>x</body></html>", status=200) for url in urls]


class FakeClean:
    def clean_many(self, pages: list[RawPage], results: list[SearchResult]) -> list[CleanedPage]:
        return [
            CleanedPage(
                source_id=index,
                title=result.title,
                url=result.url,
                text=f"上海今天多云，气温12到18度。这是第{index + 1}份资料。",
                evidence_level="high",  # type: ignore[arg-type]
            )
            for index, result in enumerate(results)
        ]


class FakeEmbed:
    def __init__(self, orthogonal: bool = False) -> None:
        self.orthogonal = orthogonal

    async def embed(self, texts: list[str], *, model: str | None = None) -> list[list[float]]:
        if self.orthogonal:
            return [[1.0, 0.0]] + [[0.0, 1.0] for _ in texts[1:]]
        return [[1.0, 0.0] for _ in texts]


class _NoopRouter:
    """这些用例只走 none/force_search，不应触达公共路由。"""

    async def route(
        self, state: str, *, include_trace: bool = True, task: str | None = None
    ) -> Any:
        raise AssertionError("本用例不应调用公共路由")


def _deps(gateway: FakeGateway, search: FakeSearch, embed: FakeEmbed, **kwargs: Any) -> AgentDeps:
    return AgentDeps(
        model_gateway=gateway,
        router_service=kwargs.get("router", _NoopRouter()),
        search_service=search,
        embedding_service=embed,
        fetch_service=kwargs.get("fetch", FakeFetch()),
        clean_service=kwargs.get("clean", FakeClean()),
        chunk_service=kwargs.get("chunk", ChunkService()),
        retrieval_service=kwargs.get("retrieval", RetrievalService()),
    )


def test_fast_path_streams_without_search() -> None:
    async def scenario() -> None:
        gateway = FakeGateway()
        search = FakeSearch()
        agent = GeneralChatAgent(_deps(gateway, search, FakeEmbed()))
        payload = await agent.validate_input({"content": "帮我翻译成英文", "search_mode": "none"})
        ctx = RunContext("run-fast")

        events = [event async for event in agent.run_stream(payload, ctx)]

        # 用户可见事件（调试事件单独校验）
        visible = [event for event in events if event["event_type"] != "debug"]
        assert visible[0] == {"event_type": "message_delta", "payload": {"delta": "你好"}}
        completed = visible[-1]
        assert completed["event_type"] == "run_completed"
        assert completed["payload"]["search_mode"] == "none"
        assert completed["payload"]["result"]["text"] == "你好世界"
        assert completed["payload"]["citations"] == []
        decide = next(
            event
            for event in events
            if event["event_type"] == "debug" and event["payload"]["stage"] == "decide"
        )
        assert decide["payload"]["source"] == "mode"
        assert gateway.stream_calls[0][0] == "chat"  # 传角色锚点，由网关展开主模型与降级候选
        assert search.calls == []
        assert gateway.complete_json_calls == 0

    run(scenario())


def test_search_path_placeholder_then_citations() -> None:
    async def scenario() -> None:
        gateway = FakeGateway(deltas=["上海今天多云。"])
        search = FakeSearch()
        embed = FakeEmbed()
        agent = GeneralChatAgent(
            _deps(gateway, search, embed, retrieval=RetrievalService(min_score=0.1))
        )
        payload = await agent.validate_input(
            {"content": "今天上海天气怎么样", "search_mode": "force_search"}
        )
        ctx = RunContext("run-search")

        events = [event async for event in agent.run_stream(payload, ctx)]

        # 首个用户可见事件必须是占位，先于搜索管线（调试事件排除在外）
        visible = [event for event in events if event["event_type"] != "debug"]
        assert visible[0] == {"event_type": "message_delta", "payload": {"delta": PLACEHOLDER}}
        assert any(event["event_type"] == "tool_called" for event in events)
        completed = visible[-1]
        assert completed["payload"]["search_mode"] == "searched"
        assert completed["payload"]["degraded"] is False
        assert completed["payload"]["result"]["text"] == "上海今天多云。"
        citations = completed["payload"]["citations"]
        assert len(citations) == 2
        assert citations[0]["index"] == 1 and citations[0]["title"] == "来源一"
        assert gateway.stream_calls[-1][0] == "chat"
        # 只把召回片段交给模型
        synthesis = gateway.stream_calls[-1][1][-1].content
        assert "[1]" in synthesis and "[3]" not in synthesis
        assert gateway.unloaded == []  # BM25 召回不再加载/卸载 embedding 模型

    run(scenario())


def test_insufficient_evidence_degrades_to_local_answer() -> None:
    async def scenario() -> None:
        gateway = FakeGateway(deltas=["不应生成"])
        search = FakeSearch()
        agent = GeneralChatAgent(_deps(gateway, search, FakeEmbed(orthogonal=True)))
        payload = await agent.validate_input(
            {"content": "量子纠缠实验的现象", "search_mode": "force_search"}
        )
        ctx = RunContext("run-insufficient")

        events = [event async for event in agent.run_stream(payload, ctx)]

        assert len(search.calls) == 1  # 默认 max_rounds=1，不再改写重搜
        assert any(event["event_type"] == "warning" for event in events)
        completed = events[-1]
        assert completed["payload"]["search_mode"] == "searched"
        assert completed["payload"]["degraded"] is True
        assert completed["payload"]["citations"] == []
        assert completed["payload"]["result"]["text"] == "不应生成"
        # 降级为对话统一模型本地直答，不调用联网合成
        assert [call[0] for call in gateway.stream_calls] == ["chat"]

    run(scenario())


def test_validate_input_rejects_empty_content() -> None:
    async def scenario() -> None:
        agent = GeneralChatAgent(_deps(FakeGateway(), FakeSearch(), FakeEmbed()))
        try:
            await agent.validate_input({"content": ""})
        except Exception as exc:
            assert type(exc).__name__ == "ValidationError"
        else:  # pragma: no cover
            raise AssertionError("空 content 必须校验失败")

    run(scenario())
