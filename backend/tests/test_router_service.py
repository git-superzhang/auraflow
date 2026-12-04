"""路由服务策略测试：低置信时复用初判与候选概率做生成式复核。"""

from __future__ import annotations

import asyncio
import json as jsonlib
from types import SimpleNamespace
from typing import Any

import pytest

from app.infra import intent_router
from app.infra import router_service as router_service_module
from app.infra.model_types import ModelOutput
from app.infra.router_service import RouterService
from app.schemas.router import RouteResult
from app.schemas.settings import RouterSettings


def base_result(**overrides: Any) -> dict[str, Any]:
    result = {
        "intent": "chat",
        "confidence": 0.9,
        "probabilities": {"chat": 0.9},
        "fallback": False,
    }
    result.update(overrides)
    return result


class SettingsStub:
    def __init__(self, router_primary: str = "qwen3-4b", decision_primary: str = "d1-2b", **overrides: Any) -> None:
        self.router = RouterSettings(**overrides)
        # reasoning = 三层第三阶段兜底生成式；decision = 三层第二阶段决策模型
        self.model = SimpleNamespace(
            reasoning=SimpleNamespace(primary=router_primary),
            decision=SimpleNamespace(primary=decision_primary),
            chat=SimpleNamespace(primary=router_primary),
            general=SimpleNamespace(primary=router_primary),
            fast=SimpleNamespace(primary=decision_primary),
        )


class FakeGateway:
    def __init__(
        self,
        intent: str = "search",
        error: Exception | None = None,
        responses: list[str | Exception] | None = None,
        decision_result: dict[str, Any] | None = None,
    ) -> None:
        self.intent = intent
        self.error = error
        self.responses = list(responses) if responses is not None else None
        self._decision_result = decision_result
        self.calls: list[tuple[str, float]] = []
        self.last_messages: list[Any] = []
        self.attempt_messages: list[list[Any]] = []
        self.decision_calls: list[str] = []
        self.verifier = self

    async def decision(
        self,
        target: str,
        state: str,
        *,
        labels: dict | None = None,
        timeout_s: float = 120.0,
        options_override: dict | None = None,
    ) -> dict[str, Any]:
        self.decision_calls.append(state)
        if self._decision_result is not None:
            return dict(self._decision_result)
        return {
            "intent": self.intent,
            "confidence": 0.9,
            "probabilities": {self.intent: 0.9},
            "fallback": False,
        }

    async def complete(
        self,
        model: str,
        messages: list[Any],
        *,
        json: bool = False,
        timeout_s: float = 60.0,
        options_override: dict[str, Any] | None = None,
    ) -> ModelOutput:
        self.calls.append((model, timeout_s))
        self.last_messages = messages
        self.attempt_messages.append(messages)
        if self.error is not None:
            raise self.error
        if self.responses is not None:
            item = self.responses.pop(0) if self.responses else ""
            if isinstance(item, Exception):
                raise item
            return ModelOutput(text=item, model=model)
        return ModelOutput(text=jsonlib.dumps({"intent": self.intent}), model=model)

    def verify_json(self, text: str, schema: type) -> Any:
        return schema(**jsonlib.loads(text))


def install_router(
    monkeypatch: pytest.MonkeyPatch,
    result: dict[str, Any],
    gateway: FakeGateway | None = None,
) -> FakeGateway | None:
    """Set gateway._decision_result so FakeGateway.decision() returns `result`.

    The real FakeGateway.decision already records decision_calls and falls
    back to _decision_result, so we never monkeypatch it.
    """
    if gateway is not None:
        gateway._decision_result = dict(result)
    return gateway


def test_high_confidence_uses_d1router(monkeypatch: pytest.MonkeyPatch) -> None:
    gateway = FakeGateway()
    install_router(monkeypatch, base_result(intent="search", confidence=0.9), gateway)
    service = RouterService(gateway, settings_getter=lambda: SettingsStub())

    result = asyncio.run(service.route("今天的新闻"))

    assert result.source == "decision"
    assert result.intent.value == "search"
    assert result.low_confidence is False
    assert gateway.decision_calls == ["今天的新闻"]
    assert gateway.calls == []


def test_low_confidence_uses_generative_model(monkeypatch: pytest.MonkeyPatch) -> None:
    gateway = FakeGateway(intent="search")
    install_router(
        monkeypatch,
        base_result(intent="chat", confidence=0.2, probabilities={"chat": 0.45, "search": 0.4}),
        gateway,
    )
    settings = SettingsStub(
        fallback_enabled=True,
        fallback_threshold=0.5,
        fallback_timeout_s=90,
    )
    service = RouterService(gateway, settings_getter=lambda: settings)

    result = asyncio.run(service.route("上海天气"))

    assert result.source == "generative"
    assert result.intent.value == "search"
    assert result.model == "qwen3-4b"
    assert result.low_confidence is True
    assert result.fallback is False
    assert gateway.calls == [("qwen3-4b", 90)]
    assert [step["stage"] for step in result.trace] == ["decision", "policy", "generative_fallback"]
    fallback_step = result.trace[-1]
    assert fallback_step["status"] == "ok"
    assert fallback_step["attempts"][0]["response"] == '{"intent": "search"}'
    assert fallback_step["request"]["options"]["num_ctx"] == 4096
    assert fallback_step["request"]["reused"] == {
        "intent": "chat",
        "confidence": 0.2,
        "probabilities": {"chat": 0.45, "search": 0.4},
    }
    assert fallback_step["request"]["state_truncated"] is False

    review_prompt = gateway.last_messages[-1].content
    assert "轻量路由初判：chat" in review_prompt
    assert "chat: 0.4500" in review_prompt
    assert "search: 0.4000" in review_prompt
    # 概率按降序进入复核上下文
    assert review_prompt.index("chat: 0.4500") < review_prompt.index("search: 0.4000")


def test_review_state_is_truncated(monkeypatch: pytest.MonkeyPatch) -> None:
    """超长输入只截取前 N 字进入复核，并在 trace 中标记。"""
    gateway = FakeGateway(intent="chat")
    install_router(
        monkeypatch,
        base_result(intent="chat", confidence=0.2, probabilities={"chat": 0.6, "search": 0.3}),
        gateway,
    )
    service = RouterService(gateway, settings_getter=lambda: SettingsStub())

    state = "问" * (router_service_module._STATE_CHAR_LIMIT + 500)
    result = asyncio.run(service.route(state))

    step = result.trace[-1]
    assert step["request"]["state_truncated"] is True
    review_prompt = gateway.last_messages[-1].content
    assert review_prompt.count("问") == router_service_module._STATE_CHAR_LIMIT
    assert "…（输入过长，已截断）" in review_prompt
    assert step["request"]["messages"][1]["content"] == review_prompt


def test_generative_retry_records_all_attempts(monkeypatch: pytest.MonkeyPatch) -> None:
    """第一次输出非法时应带上修正提示重试，并完整记录两次原始返回。"""
    gateway = FakeGateway(responses=['{"intent": "unknown"}', '{"intent": "search"}'])
    install_router(
        monkeypatch,
        base_result(intent="chat", confidence=0.2, probabilities={"chat": 0.6, "search": 0.3}),
        gateway,
    )
    service = RouterService(gateway, settings_getter=lambda: SettingsStub())

    result = asyncio.run(service.route("上海天气"))

    step = result.trace[-1]
    assert step["status"] == "ok"
    assert result.intent.value == "search"
    assert [attempt["attempt"] for attempt in step["attempts"]] == [1, 2]
    assert step["attempts"][0]["response"] == '{"intent": "unknown"}'
    assert "error" in step["attempts"][0]
    assert step["attempts"][1]["parsed"] == {"intent": "search"}
    # 第二次调用带上了修正提示
    assert "输出必须是合法 JSON" in gateway.attempt_messages[1][-1].content
    assert step["elapsed_ms"] >= 0


def test_low_confidence_fallback_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    gateway = FakeGateway()
    install_router(monkeypatch, base_result(intent="chat", confidence=0.2), gateway)
    service = RouterService(
        gateway, settings_getter=lambda: SettingsStub(fallback_enabled=False)
    )

    result = asyncio.run(service.route("随便聊聊"))

    assert result.source == "decision"
    assert result.intent.value == "chat"
    assert result.low_confidence is True
    assert gateway.calls == []


def test_router_failure_also_triggers_generative(monkeypatch: pytest.MonkeyPatch) -> None:
    gateway = FakeGateway(intent="search")
    install_router(monkeypatch, base_result(intent="chat", confidence=0.0, fallback=True), gateway)
    service = RouterService(
        gateway,
        settings_getter=lambda: SettingsStub(fallback_enabled=True, router_primary="qwen3-4b"),
    )

    result = asyncio.run(service.route("今天有什么新闻"))

    assert result.source == "generative"
    assert result.intent.value == "search"
    assert result.fallback is False
    assert result.low_confidence is True


def test_generative_failure_keeps_d1router_result(monkeypatch: pytest.MonkeyPatch) -> None:
    gateway = FakeGateway(error=RuntimeError("boom"))
    install_router(monkeypatch, base_result(intent="chat", confidence=0.2), gateway)
    service = RouterService(gateway, settings_getter=lambda: SettingsStub())

    result = asyncio.run(service.route("随便聊聊"))

    assert result.source == "decision"
    assert result.intent.value == "chat"
    assert result.low_confidence is True


def test_threshold_is_strict(monkeypatch: pytest.MonkeyPatch) -> None:
    gateway = FakeGateway()
    install_router(monkeypatch, base_result(intent="chat", confidence=0.5), gateway)
    service = RouterService(
        gateway, settings_getter=lambda: SettingsStub(fallback_threshold=0.5)
    )

    result = asyncio.run(service.route("随便聊聊"))

    assert result.source == "decision"
    assert result.low_confidence is False
    assert gateway.calls == []


def test_decision_uses_provider_id_and_decrypted_api_key(
    temp_db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """决策走 gateway.decision()，provider key 解析由 ModelGateway 负责。

    这里只验证 RouterService._decision_route() 把 decision_primary
    配置的模型 key 正确传给 gateway.decision()，并把结果与 model_id
    原样返回。Provider 解析链在 ModelGateway 自己的测试里覆盖。
    """
    captured: dict[str, Any] = {}

    class DecisionCapturingGateway(FakeGateway):
        async def decision(self, target, state, **kw):
            captured["target"] = target
            captured["state"] = state
            captured.update(kw)
            return base_result(intent="search", confidence=0.9)

    gateway = DecisionCapturingGateway()
    settings = SettingsStub(decision_primary="decision-model")
    service = RouterService(gateway, settings_getter=lambda: settings)

    result, model_id = asyncio.run(service._decision_route("今天的新闻", False, None))

    assert result["intent"] == "search"
    assert model_id == "decision-model"
    assert captured["target"] == "decision-model"
    assert captured["state"] == "今天的新闻"


def test_generative_usage_is_scoped_to_route_log(
    temp_db: None, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """route_log.tokens 只累计本次 reasoning 调用，不按 request 混入后续聊天。"""
    from sqlalchemy import select
    from app.db.models import RouteLog
    from app.db.session import get_session_factory

    gateway = FakeGateway(intent="search")
    install_router(
        monkeypatch,
        base_result(intent="chat", confidence=0.2, probabilities={"chat": 0.4}),
        gateway,
    )
    original_complete = gateway.complete

    async def complete_with_usage(*args: Any, **kwargs: Any) -> ModelOutput:
        output = await original_complete(*args, **kwargs)
        output.prompt_tokens = 11
        output.completion_tokens = 7
        return output

    monkeypatch.setattr(gateway, "complete", complete_with_usage)
    captured: dict[str, Any] = {}

    class RecordingVectorLayer:
        async def record_route(self, entry: dict[str, Any]) -> None:
            captured.update(entry)

    async def scenario() -> None:
        service = RouterService(gateway, settings_getter=lambda: SettingsStub())

        class NoVectorStatsLayer(RecordingVectorLayer):
            def last_stats(self):
                return {}

            def writeback_reason(self, *args):
                return "disabled"

        service.vector_layer = NoVectorStatsLayer()  # type: ignore[assignment]
        result = await service.route(
            "今天天气", task="general_chat", allow_writeback=False
        )
        assert result.source == "generative"
        for task in list(service._log_tasks):
            await task
        assert captured["tokens"] == 18

        # 验证实际 ORM 字段也接受并保存该值。
        from app.infra.vector_store import VectorStore
        from app.config import Config

        store = VectorStore(tmp_path / "route-usage", Config())
        await store.record_route(captured)
        async with get_session_factory()() as session:
            row = (await session.execute(select(RouteLog))).scalars().one()
            assert row.tokens == 18

    asyncio.run(scenario())


def test_finalize_marks_default_chat_fallback_for_enum_intent(temp_db: None) -> None:
    """IntentLabel.Chat 不能被 str() 写成 'IntentLabel.CHAT' 而漏记默认 chat。"""

    async def scenario() -> None:
        class RecordingVectorLayer:
            def __init__(self) -> None:
                self.entry: dict[str, Any] | None = None

            async def record_route(self, entry: dict[str, Any]) -> None:
                self.entry = entry

        layer = RecordingVectorLayer()
        service = RouterService(FakeGateway(), vector_layer=layer)  # type: ignore[arg-type]
        result = RouteResult(
            intent="chat",
            confidence=0.0,
            probabilities={},
            fallback=True,
            source="decision",
            model="",
        )
        service._finalize("hello", result, stage="decision", task="general_chat")
        for task in list(service._log_tasks):
            await task
        assert layer.entry is not None
        assert layer.entry["decision_fallback"] is True
        assert layer.entry["default_chat_fallback"] is True

    asyncio.run(scenario())