"""M3 验收测试：联网判定优先级与纯意图路由集成。"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from pydantic import ValidationError

from app.domain.pipeline.decision import SearchDecisionService
from app.schemas.router import IntentLabel, RouteResult, RouterDecision


def run(coro: Any) -> Any:
    return asyncio.run(coro)


class FakeRouter:
    """记录调用并返回预置结果的公共路由替身。"""

    def __init__(self, **overrides: Any) -> None:
        self.calls: list[str] = []
        self.result: dict[str, Any] = {
            "intent": "chat",
            "confidence": 0.9,
            "probabilities": {},
            "fallback": False,
            "source": "decision",
            "model": "fake-decision",
            "low_confidence": False,
            "elapsed_ms": 1,
        }
        self.result.update(overrides)

    async def route(
        self, state: str, *, include_trace: bool = True, task: str | None = None
    ) -> RouteResult:
        self.calls.append(state)
        return RouteResult(**self.result)


def stub_route(**overrides: Any) -> FakeRouter:
    """构造公共路由替身；调用记录在返回实例的 calls 上。"""
    return FakeRouter(**overrides)


def test_force_search_skips_hard_rules_and_router() -> None:
    """force_search 最高优先级：即使命中必不搜，也直接联网且不调用路由。"""
    router = stub_route()

    async def scenario() -> None:
        service = SearchDecisionService(router)

        for kwargs in ({"force_search": True}, {"search_mode": "force_search"}):
            decision = await service.decide("帮我把这句话翻译成英文", **kwargs)
            assert decision.need_search is True
            assert decision.label is IntentLabel.SEARCH
            assert decision.reason == "force_search"
            assert decision.rewritten_queries == ["帮我把这句话翻译成英文"]

    run(scenario())
    assert router.calls == []


def test_hard_rule_must_search_wins_over_must_not() -> None:
    """必搜正则优先于必不搜。"""
    router = stub_route()

    async def scenario() -> None:
        service = SearchDecisionService(router)

        decision = await service.decide("今天的股票行情怎么样")
        assert decision.need_search is True
        assert decision.label is IntentLabel.SEARCH
        assert decision.rewritten_queries == ["今天的股票行情怎么样"]

        # 同时含「今天」与「翻译」时，必搜仍优先
        mixed = await service.decide("帮我翻译今天的新闻")
        assert mixed.need_search is True

    run(scenario())
    assert router.calls == []


@pytest.mark.parametrize(
    ("query", "label"),
    [
        ("帮我把这句话翻译成英文", IntentLabel.TRANSLATE),
        ("帮我改写一下这段话", IntentLabel.REWRITE),
        ("求解这个方程", IntentLabel.MATH),
        ("证明这个推理是否成立", IntentLabel.LOGIC),
        ("你是谁？", IntentLabel.CHAT),
    ],
)
def test_hard_rule_must_not_search(query: str, label: IntentLabel) -> None:
    """必不搜正则命中即不联网，且不调用路由。"""
    router = stub_route()

    async def scenario() -> None:
        decision = await SearchDecisionService(router).decide(query)
        assert decision.need_search is False
        assert decision.label is label
        assert decision.reason == "hard_rule_must_not_search"

    run(scenario())
    assert router.calls == []


def test_long_text_summary_is_must_not_search() -> None:
    """超过 1500 字的长文按 SUMMARIZE 判定为不联网。"""
    router = stub_route()

    async def scenario() -> None:
        decision = await SearchDecisionService(router).decide(
            "这是一段很长的文章。" + "内容" * 800
        )
        assert decision.need_search is False
        assert decision.label is IntentLabel.SUMMARIZE
        assert decision.reason == "hard_rule_long_text_summarize"

    run(scenario())
    assert router.calls == []


def test_search_mode_none_forces_no_search() -> None:
    """search_mode=none 时即使命中必搜也不联网。"""
    router = stub_route()

    async def scenario() -> None:
        decision = await SearchDecisionService(router).decide(
            "今天上海天气怎么样", search_mode="none"
        )
        assert decision.need_search is False
        assert decision.reason == "search_mode_none"

    run(scenario())
    assert router.calls == []


def test_empty_query_does_not_call_router() -> None:
    router = stub_route()

    async def scenario() -> None:
        decision = await SearchDecisionService(router).decide("   ")
        assert decision.need_search is False
        assert decision.reason == "empty_query"

    run(scenario())
    assert router.calls == []


@pytest.mark.parametrize(
    "intent",
    ["chat", "translate", "rewrite", "summarize", "math", "logic", "code"],
)
def test_non_search_intent_never_searches(intent: str) -> None:
    """只有 search 意图联网；其他意图无论 confidence 多低都不联网。"""
    router = stub_route(intent=intent, confidence=0.1)

    async def scenario() -> None:
        decision = await SearchDecisionService(router).decide("上海有什么好玩的")
        assert decision.need_search is False
        assert decision.label is IntentLabel(intent)
        assert decision.confidence == 0.1
        assert decision.rewritten_queries == []

    run(scenario())
    assert router.calls == ["上海有什么好玩的"]


def test_search_intent_uses_original_query() -> None:
    """search 意图联网，检索式使用用户原始输入。"""
    router = stub_route(intent="search", confidence=0.8)

    async def scenario() -> None:
        decision = await SearchDecisionService(router).decide("上海有什么好玩的")
        assert decision.need_search is True
        assert decision.label is IntentLabel.SEARCH
        assert decision.reason == "router:search"
        assert decision.rewritten_queries == ["上海有什么好玩的"]

    run(scenario())
    assert router.calls == ["上海有什么好玩的"]


def test_router_fallback_defaults_to_chat() -> None:
    """路由失败返回安全默认值：chat 且不联网。"""
    router = stub_route(intent="chat", confidence=0.0, fallback=True)

    async def scenario() -> None:
        decision = await SearchDecisionService(router).decide("上海有什么好玩的")
        assert decision.need_search is False
        assert decision.label is IntentLabel.CHAT
        assert decision.confidence == 0.0
        assert decision.reason == "router_fallback"
        assert decision.rewritten_queries == []

    run(scenario())
    assert len(router.calls) == 1


def test_generative_reroute_takes_effect() -> None:
    """低置信经生成式重路由后，按新意图决策并标记来源。"""
    router = stub_route(
        intent="search",
        confidence=0.2,
        source="generative",
        low_confidence=True,
    )

    async def scenario() -> None:
        decision = await SearchDecisionService(router).decide("随便聊聊")
        assert decision.need_search is True
        assert decision.label is IntentLabel.SEARCH
        assert decision.reason == "router:generative:search"
        assert decision.rewritten_queries == ["随便聊聊"]

    run(scenario())


def test_router_decision_schema_constraints() -> None:
    """confidence 越界与检索式超过 3 条应校验失败。"""
    with pytest.raises(ValidationError):
        RouterDecision(
            need_search=True,
            label=IntentLabel.SEARCH,
            confidence=1.2,
            reason="x",
        )
    with pytest.raises(ValidationError):
        RouterDecision(
            need_search=True,
            label=IntentLabel.SEARCH,
            confidence=0.9,
            reason="x",
            rewritten_queries=["1", "2", "3", "4"],
        )


@pytest.mark.parametrize(
    ("reason", "expected"),
    [
        ("force_search", "forced"),
        ("search_mode_none", "mode"),
        ("empty_query", "mode"),
        ("hard_rule_must_search", "rule"),
        ("hard_rule_must_not_search", "rule"),
        ("hard_rule_long_text_summarize", "rule"),
        ("router_fallback", "fallback"),
        ("router:search", "model"),
        ("router:chat", "model"),
    ],
)
def test_decision_source_mapping(reason: str, expected: str) -> None:
    """reason → 判定来源映射：forced/mode/rule/fallback/model。"""
    decision = RouterDecision(
        need_search=True,
        label=IntentLabel.SEARCH,
        confidence=0.9,
        reason=reason,
    )
    assert decision.source == expected
