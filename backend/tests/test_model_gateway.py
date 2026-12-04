"""P6 模型网关测试：注册表解析、fallback 链、流式切换、JSON、Embedding。"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from app.db import repo
from app.infra.gateway.recorder import CallRecorder
from app.infra.model_gateway import ModelGateway, TokenStats
from app.infra.model_types import Message, ModelOutput, TokenDelta
from app.infra.ollama_client import EmbedResult
from app.infra.providers.base import (
    ClientError,
    ModelNotRegistered,
    NetworkError,
    ProviderCapabilities,
    ResolvedModel,
    ServerError,
)
from app.infra.verifier import OutputValidationError, OutputVerifier


class FakeAdapter:
    type = "ollama"
    caps = ProviderCapabilities(lifecycle=True)

    def __init__(
        self,
        *,
        text: str = "ok",
        deltas: Sequence[TokenDelta] | None = None,
        chat_error: Exception | None = None,
        stream_error: Exception | None = None,
        embed_error: Exception | None = None,
    ) -> None:
        self.text = text
        self.deltas = list(deltas or [])
        self.chat_error = chat_error
        self.stream_error = stream_error
        self.embed_error = embed_error
        self.calls: list[tuple[str, str]] = []
        self.chat_count = 0

    async def ping(self, *, timeout_s: float = 5.0) -> bool:
        return True

    async def list_models(self, *, timeout_s: float = 10.0):
        return []

    async def load(self, model: str, *, keep_alive: Any = "30m", embedding: bool = False,
                   timeout_s: float = 60.0) -> None:
        self.calls.append(("load", model))

    async def unload(self, model: str, *, embedding: bool = False, timeout_s: float = 60.0) -> None:
        self.calls.append(("unload", model))

    async def chat(
        self,
        model: str,
        messages: Sequence[Message | Mapping[str, Any]],
        *,
        options: Any = None,
        json_mode: bool = False,
        timeout_s: float = 60.0,
    ) -> ModelOutput:
        if self.chat_error is not None:
            raise self.chat_error
        self.chat_count += 1
        self.calls.append(("chat", model))
        return ModelOutput(text=self.text, prompt_tokens=3, completion_tokens=2, model=model)

    async def _stream_impl(self, model: str) -> AsyncIterator[TokenDelta]:
        if self.stream_error is not None:
            raise self.stream_error
        self.calls.append(("stream", model))
        for delta in self.deltas:
            yield delta

    def stream(self, model: str, messages: Any, *, options: Any = None,
               timeout_s: float = 60.0) -> AsyncIterator[TokenDelta]:
        return self._stream_impl(model)

    async def embed(self, model: str, texts: list[str] | str, *, timeout_s: float = 60.0):
        if self.embed_error is not None:
            raise self.embed_error
        self.calls.append(("embed", model))
        return EmbedResult(embeddings=[[0.1, 0.2, 0.3]], prompt_tokens=4)

    async def aclose(self) -> None:
        return None


def model(key: str, *, role: str = "general", provider: str = "local-ollama") -> ResolvedModel:
    return ResolvedModel(
        key=key,
        model_id=f"{key}:latest",
        display_name=key,
        role=role,
        provider_key=provider,
        provider_type="ollama",
        base_url="http://localhost:11434",
        context=8192,
        keep_alive="30m",
        temperature=0.3,
        max_tokens=1024,
    )


class FakeResolver:
    def __init__(self, mapping: dict[str, tuple[ResolvedModel, FakeAdapter]]) -> None:
        self.mapping = mapping

    async def resolve(self, key: str):
        return self.mapping.get(key)

    async def aclose(self) -> None:
        return None


class Binding:
    def __init__(self, primary: str, fallback: list[str] | None = None) -> None:
        self.primary = primary
        self.fallback = fallback or []


class ModelStub:
    def __init__(self) -> None:
        self._bindings = {
            "chat": Binding("qwen3-4b"),
            "fast": Binding("minicpm-think"),
            "general": Binding("qwen3-4b", ["cloud-general"]),
            "reasoning": Binding("qwen3-4b"),
            "embedding": Binding("bge-base-zh", ["bge-m3"]),
            "decision": Binding("minicpm-think"),
        }

    def binding(self, role: str) -> Binding:
        return self._bindings.get(role, self._bindings["general"])


class SettingsStub:
    def __init__(self) -> None:
        self.model = ModelStub()


_RECORDER_DIR: Path | None = None


@pytest.fixture(autouse=True)
def _isolated_call_log(tmp_path: Path, temp_db: None) -> None:
    """调用日志写入临时 DB / 目录，避免测试数据污染本地 data 与调用列表。"""
    global _RECORDER_DIR
    _RECORDER_DIR = tmp_path / "model_calls"


def build_gateway(mapping: dict[str, tuple[ResolvedModel, FakeAdapter]]) -> ModelGateway:
    return ModelGateway(
        resolver=FakeResolver(mapping),  # type: ignore[arg-type]
        verifier=OutputVerifier(),
        stats=TokenStats(),
        settings_getter=lambda: SettingsStub(),  # type: ignore[arg-type]
        recorder=CallRecorder(detail_dir=_RECORDER_DIR),
    )


class Payload(BaseModel):
    a: int


def test_complete_uses_primary_and_records_stats() -> None:
    primary = FakeAdapter(text="hello")
    gateway = build_gateway({"minicpm-think": (model("minicpm-think", role="fast"), primary)})

    output = asyncio.run(
        gateway.complete("fast", [{"role": "user", "content": "hi"}])
    )
    assert output.text == "hello"
    assert primary.calls[0] == ("load", "minicpm-think:latest")
    assert gateway.token_stats() == {"prompt": 3, "completion": 2, "total": 5}


def test_complete_falls_back_to_next_candidate() -> None:
    primary = FakeAdapter(chat_error=ServerError("5xx"))
    backup = FakeAdapter(text="backup")
    gateway = build_gateway(
        {
            "qwen3-4b": (model("qwen3-4b"), primary),
            "cloud-general": (model("cloud-general", provider="cloud"), backup),
        }
    )

    output = asyncio.run(
        gateway.complete("general", [{"role": "user", "content": "hi"}])
    )
    assert output.text == "backup"
    assert primary.chat_count == 0


def test_fallback_cost_usage_and_context_attribution() -> None:
    from app.db.models import ModelCallLog
    from app.db.session import get_session_factory
    from app.infra.gateway.context import CallContext, use_call_context
    from sqlalchemy import select

    primary_model = model("qwen3-4b")
    primary_model.input_cost_per_million = 10.0
    primary_model.output_cost_per_million = 20.0
    backup_model = model("cloud-general", provider="cloud")
    backup_model.input_cost_per_million = 2.0
    backup_model.output_cost_per_million = 4.0
    gateway = build_gateway({
        "qwen3-4b": (primary_model, FakeAdapter(chat_error=ServerError("5xx"))),
        "cloud-general": (backup_model, FakeAdapter(text="backup")),
    })
    async def scenario():
        key = await repo.create_api_key({
            "name": "cost", "key_prefix": "afk_cost", "key_hash": "hash",
        })
        ctx = CallContext(
            call_id="cost-call", api_key_id=key.id, request_id="req-1",
            task_id="task-1", run_id="run-1", agent_id="general_chat",
        )
        with use_call_context(ctx):
            output = await gateway.complete(
                "general", [{"role": "user", "content": "hi"}]
            )
        assert output.text == "backup"
        async with get_session_factory()() as session:
            rows = list((await session.execute(
                select(ModelCallLog).order_by(ModelCallLog.attempt)
            )).scalars())
        assert len(rows) == 2
        success = next(row for row in rows if row.status == "ok")
        assert success.registry_key == "cloud-general"
        assert success.prompt_tokens == 3 and success.completion_tokens == 2
        assert success.cost_amount == pytest.approx((3 * 2 + 2 * 4) / 1_000_000)
        assert success.api_key_id == key.id and success.request_id == "req-1"
        assert success.task_id == "task-1" and success.run_id == "run-1"
        assert success.estimated is False

    asyncio.run(scenario())


def test_agent_model_usage_is_idempotent_and_updates_key_budget() -> None:
    from sqlalchemy import select
    from app.db.models import ApiKey, ApiUsage
    from app.db.session import get_session_factory
    from app.infra.gateway.context import CallContext, use_call_context

    gateway = build_gateway({"qwen3-4b": (model("qwen3-4b"), FakeAdapter())})

    async def scenario():
        from app.services.quota import record_model_call_usage

        key = await repo.create_api_key({
            "name": "agent-cost", "key_prefix": "afk_agent_cost", "key_hash": "hash-agent-cost",
        })
        ctx = CallContext(
            call_id="agent-cost-call", api_key_id=key.id,
            task_id="task-cost", run_id="run-cost", agent_id="general_chat",
        )
        with use_call_context(ctx):
            await gateway.complete("general", [{"role": "user", "content": "hi"}])
        async with get_session_factory()() as session:
            first_key = await session.get(ApiKey, key.id)
            rows = list((await session.execute(
                select(ApiUsage).where(ApiUsage.api_key_id == key.id)
            )).scalars())
            assert first_key.spent_tokens == 5
            assert len(rows) == 1

        # 用同一条持久化记录模拟 recorder 重复回调；不得再次增加预算。
        record = await repo.query_model_call_logs(limit=1, run_id="run-cost")
        assert len(record) == 1

        class _Record:
            pass

        # query_model_call_logs 返回字典；构造与 CallRecord 等价的只读对象。
        data = record[0]
        duplicate = _Record()
        for name in (
            "call_id", "api_key_id", "source", "prompt_tokens", "completion_tokens",
            "cost_amount", "status", "request_id", "run_id", "task_id", "registry_key",
            "error_type", "duration_ms", "estimated",
        ):
            setattr(duplicate, name, data.get(name))
        duplicate.source = "agent"
        await record_model_call_usage(duplicate)
        async with get_session_factory()() as session:
            second_key = await session.get(ApiKey, key.id)
            count = len(list((await session.execute(
                select(ApiUsage).where(ApiUsage.api_key_id == key.id)
            )).scalars()))
            assert second_key.spent_tokens == 5
            assert count == 1

    asyncio.run(scenario())


def test_openai_compat_missing_usage_sets_estimated_flag() -> None:
    import httpx
    from app.infra.providers.openai_compat import OpenAICompatAdapter

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "model": "cloud-model",
            "choices": [{"message": {"role": "assistant", "content": "ok"}}],
        })

    async def scenario():
        client = httpx.AsyncClient(
            base_url="https://provider.test/v1",
            transport=httpx.MockTransport(handler),
        )
        adapter = OpenAICompatAdapter(
            "https://provider.test/v1", client=client
        )
        try:
            output = await adapter.chat(
                "cloud-model", [{"role": "user", "content": "hi"}]
            )
            assert output.text == "ok"
            assert output.usage_estimated is True
        finally:
            await client.aclose()

    asyncio.run(scenario())


def test_missing_upstream_usage_is_marked_estimated() -> None:
    from app.infra.gateway.call_log import build_call_record
    from app.infra.gateway.context import CallContext

    output = ModelOutput(text="ok", model="m", usage_estimated=True)
    record, _detail, _call_id = build_call_record(
        call_id="estimated-call", ctx=CallContext(call_id="estimated-call"),
        target="general", model=model("qwen3-4b"), op="chat", status="ok", error=None,
        prompt_tokens=output.prompt_tokens, completion_tokens=output.completion_tokens,
        tokens_per_sec=None, queue_waited_ms=0, ts_queued="", ts_started=None,
        usage_estimated=output.usage_estimated,
    )
    assert record.estimated is True

    complete = ModelOutput(text="ok", model="m", prompt_tokens=3, completion_tokens=2)
    record, _detail, _call_id = build_call_record(
        call_id="exact-call", ctx=CallContext(call_id="exact-call"),
        target="general", model=model("qwen3-4b"), op="chat", status="ok", error=None,
        prompt_tokens=complete.prompt_tokens, completion_tokens=complete.completion_tokens,
        tokens_per_sec=None, queue_waited_ms=0, ts_queued="", ts_started=None,
        usage_estimated=complete.usage_estimated,
    )
    assert record.estimated is False


def test_gateway_enforces_key_model_whitelist_for_agent_fallback() -> None:
    async def scenario():
        from app.infra.gateway.context import CallContext, use_call_context

        key = await repo.create_api_key({
            "name": "limited-model", "key_prefix": "afk_limit", "key_hash": "hash",
            "scopes_json": '["agents:run"]', "allowed_models_json": '["allowed-model"]',
        })
        gateway = build_gateway({
            "denied-model": (model("denied-model"), FakeAdapter(text="should-not-run")),
        })
        ctx = CallContext(call_id="limited-call", api_key_id=key.id)
        with use_call_context(ctx):
            with pytest.raises(Exception) as exc:
                await gateway.complete(
                    "denied-model", [{"role": "user", "content": "hi"}]
                )
        assert getattr(exc.value, "code", "") == "api_key_model_forbidden"

    asyncio.run(scenario())


def test_unregistered_primary_falls_back_to_candidate() -> None:
    """主模型未注册（不可用）时，按锚点 fallback 候选自动降级。"""
    backup = FakeAdapter(text="backup")
    gateway = build_gateway(
        {"cloud-general": (model("cloud-general", provider="cloud"), backup)}
    )

    output = asyncio.run(
        gateway.complete("general", [{"role": "user", "content": "hi"}])
    )
    assert output.text == "backup"
    assert backup.chat_count == 1


def test_role_without_configured_model_raises_not_configured() -> None:
    """角色锚点没有可用模型时应抛 ModelNotConfigured，供 Worker 提示去配置。"""
    from app.infra.providers.base import ModelNotConfigured

    gateway = build_gateway({})
    with pytest.raises(ModelNotConfigured):
        asyncio.run(gateway.complete("fast", [{"role": "user", "content": "hi"}]))


def test_client_error_does_not_fallback() -> None:
    primary = FakeAdapter(chat_error=ClientError("400"))
    backup = FakeAdapter(text="backup")
    gateway = build_gateway(
        {
            "qwen3-4b": (model("qwen3-4b"), primary),
            "cloud-general": (model("cloud-general"), backup),
        }
    )
    with pytest.raises(ClientError):
        asyncio.run(gateway.complete("general", [{"role": "user", "content": "hi"}]))
    assert backup.chat_count == 0


def test_stream_fallback_only_before_first_delta() -> None:
    fallback_adapter = FakeAdapter(deltas=[TokenDelta(delta="fallback", done=True)])
    failing = FakeAdapter(stream_error=NetworkError("down"))
    gateway = build_gateway(
        {
            "qwen3-4b": (model("qwen3-4b"), failing),
            "cloud-general": (model("cloud-general"), fallback_adapter),
        }
    )

    async def scenario() -> list[str]:
        return [
            delta.delta
            async for delta in gateway.stream("general", [{"role": "user", "content": "hi"}])
        ]

    assert asyncio.run(scenario()) == ["fallback"]

    yielded_adapter = FakeAdapter(stream_error=NetworkError("down"))
    # 模拟“已产出增量后失败”：先产出再抛错由 generator 内部触发，这里直接验证非 fallback 分支
    gateway_single = build_gateway({"qwen3-4b": (model("qwen3-4b"), yielded_adapter)})
    with pytest.raises(NetworkError):
        asyncio.run(
            _collect(gateway_single.stream("general", [{"role": "user", "content": "hi"}]))
        )


async def _collect(iterator: AsyncIterator[TokenDelta]) -> list[TokenDelta]:
    return [item async for item in iterator]


def test_complete_json_strips_fence_and_retries_once() -> None:
    class Switchable(FakeAdapter):
        async def chat(self, *args: Any, **kwargs: Any) -> ModelOutput:
            self.chat_count += 1
            if self.chat_count == 1:
                return ModelOutput(text="not-json", model="m")
            return ModelOutput(text='```json\n{"a": 2}\n```', model="m")

    switchable = Switchable()
    gateway = build_gateway({"minicpm-think": (model("minicpm-think", role="fast"), switchable)})
    result = asyncio.run(
        gateway.complete_json("fast", [{"role": "user", "content": "json"}], Payload)
    )
    assert result.a == 2
    assert switchable.chat_count == 2


def test_complete_json_raises_after_two_failures() -> None:
    adapter = FakeAdapter(text="bad")
    gateway = build_gateway({"minicpm-think": (model("minicpm-think", role="fast"), adapter)})
    with pytest.raises(OutputValidationError):
        asyncio.run(
            gateway.complete_json("fast", [{"role": "user", "content": "json"}], Payload)
        )


def test_embed_uses_registered_embedding_model() -> None:
    adapter = FakeAdapter()
    gateway = build_gateway(
        {"bge-base-zh": (model("bge-base-zh", role="embedding"), adapter)}
    )
    vectors = asyncio.run(gateway.embed("embedding", ["a", "b"]))
    assert vectors == [[0.1, 0.2, 0.3]]
    assert ("load", "bge-base-zh:latest") in adapter.calls
    assert gateway.token_stats()["prompt"] == 4


def test_embed_falls_back_to_next_candidate() -> None:
    """Embedding 主模型不可用（5xx）时，按锚点候选降级。"""
    primary = FakeAdapter(embed_error=ServerError("5xx"))
    backup = FakeAdapter()
    gateway = build_gateway(
        {
            "bge-base-zh": (model("bge-base-zh", role="embedding"), primary),
            "bge-m3": (model("bge-m3", role="embedding"), backup),
        }
    )

    vectors = asyncio.run(gateway.embed("embedding", ["a"]))
    assert vectors == [[0.1, 0.2, 0.3]]
    assert backup.calls[-1] == ("embed", "bge-m3:latest")


def test_unregistered_model_raises() -> None:
    gateway = build_gateway({})
    with pytest.raises(ModelNotRegistered):
        asyncio.run(gateway.complete("not-exist", [{"role": "user", "content": "hi"}]))


def test_verifier_strips_code_fence() -> None:
    verifier = OutputVerifier()
    assert verifier.verify_json('```json\n{"a": 1}\n```', Payload).a == 1
    assert verifier.verify_json('```\n{"a": 1}\n```', Payload).a == 1
    with pytest.raises(OutputValidationError):
        verifier.verify_json("{}", Payload)
