"""ModelGateway 统一入口（P6 §3 + P7 §5）。

业务代码只通过本类接触模型：传**逻辑角色**（fast/general/reasoning/embedding/router）
或 registry key，内部由 RegistryResolver 解析为「注册模型 + Provider 适配器」，
失败时按锚点 fallback 链有序切换（可跨 Provider）。

P7 改造：在 complete/stream/embed 外包 LaneGate 排队 + CallRecorder 日志。
Agent/服务层代码零改动即可获得受控并发。

P8 扩展：日志时间戳补全（入队/开始/结束）、排队中/在途取消与插队。
对外方法签名保持不变：complete / stream / complete_json / embed / ensure_loaded /
unload / resolve / token_stats / aclose。
"""

from __future__ import annotations

import asyncio
import json
import logging
import hashlib
import math
import time
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from typing import Any, TypeVar

from pydantic import BaseModel

from app.db.base import utcnow_iso
from app.api.errors import ApiError
from app.infra.gateway.context import (
    CallContext,
    CallSource,
    Priority,
    get_current_context,
)
from app.infra.gateway.fallback import build_anchor_keys, build_chain
from app.infra.gateway.lane import (
    BreakerOpen,
    CallCancelled,
    CallRequest,
    LaneManager,
    QueueOverflow,
    QueueTimeout,
)
from app.infra.gateway.recorder import CallRecorder, CallRecord
from app.infra.model_types import Message, ModelOutput, TokenDelta
from app.infra.providers.base import (
    ROLE_NAMES,
    ChatOptions,
    ClientError,
    ModelNotConfigured,
    ModelNotRegistered,
    NetworkError,
    ProviderAdapter,
    ResolvedModel,
    ServerError,
)
from app.infra.providers.resolver import RegistryResolver
from app.infra.slot_arbiter import WarmupManager
from app.infra.verifier import OutputValidationError, OutputVerifier
from app.runtime_settings import RuntimeSettings, get_runtime_settings

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

# 向后兼容：旧代码可能捕获 UnknownModelError
UnknownModelError = ModelNotRegistered

# 单条消息的结构开销（role 分隔等）保守估算
_MESSAGE_OVERHEAD_TOKENS = 8


def _estimate_tokens(text: str) -> int:
    """无 tokenizer 时的保守估算：CJK 1 字≈1 token，其余 4 字符≈1 token。"""
    if not text:
        return 0
    cjk = sum(
        1 for char in text if "\u4e00" <= char <= "\u9fff" or "\u3040" <= char <= "\u30ff"
    )
    return cjk + math.ceil((len(text) - cjk) / 4)


class TokenStats:
    """token 统计（docs/03-模块/模型网关.md §9）。"""

    def __init__(self) -> None:
        self.prompt = 0
        self.completion = 0

    def record(self, prompt: int = 0, completion: int = 0) -> None:
        self.prompt += max(int(prompt), 0)
        self.completion += max(int(completion), 0)

    @property
    def total(self) -> int:
        return self.prompt + self.completion

    def snapshot(self) -> dict[str, int]:
        return {"prompt": self.prompt, "completion": self.completion, "total": self.total}


# ---- 截断预览 ----

_PREVIEW_CHARS = 500


def _truncate_preview(text: str) -> str:
    if not text:
        return ""
    if len(text) <= _PREVIEW_CHARS:
        return text
    return text[:_PREVIEW_CHARS] + "...(truncated)"


def _prompt_preview(messages: Sequence[Message | Mapping[str, Any]]) -> str:
    """从消息序列生成预览（首条 user 内容 + 累计）。"""
    if not messages:
        return ""
    parts: list[str] = []
    for item in messages[:4]:
        if isinstance(item, Message):
            content = item.content
        else:
            content = str(item.get("content", ""))
        if content:
            parts.append(content.strip())
    merged = "\n".join(parts)
    return _truncate_preview(merged)


class ModelGateway:
    """模型统一入口（P7：接入 Lane + Recorder；P8：控制能力 + 完整日志）。"""

    def __init__(
        self,
        resolver: RegistryResolver,
        verifier: OutputVerifier | None = None,
        stats: TokenStats | None = None,
        warmup: WarmupManager | None = None,
        *,
        settings_getter: Callable[[], RuntimeSettings] | None = None,
        lane_manager: Any | None = None,
        recorder: CallRecorder | None = None,
    ) -> None:
        self.resolver = resolver
        self.verifier = verifier or OutputVerifier()
        self.stats = stats or TokenStats()
        self.warmup = warmup or WarmupManager()
        self._get_settings = settings_getter or get_runtime_settings
        self.lanes = lane_manager or LaneManager()
        self.recorder = recorder or CallRecorder()

    @classmethod
    def from_config(cls, _config: Any = None) -> "ModelGateway":
        """按数据库注册表装配默认网关；未迁移/空表时退化为无可用模型。"""
        return cls(resolver=RegistryResolver())

    async def aclose(self) -> None:
        await self.resolver.aclose()

    # ---- 解析（fallback 链构建已迁入 gateway/fallback.py） ----

    def _anchor_keys(self, target: str) -> list[str]:
        """把角色名或 registry key 展开为有序候选 key 列表。"""
        return build_anchor_keys(target, self._get_settings())

    async def _chain(self, target: str) -> list[tuple[ResolvedModel, ProviderAdapter]]:
        return await build_chain(target, self._get_settings(), self.resolver)

    async def resolve(self, target: str) -> ResolvedModel:
        """解析首个可用候选（保留旧接口语义）。"""
        chain = await self._chain(target)
        return chain[0][0]

    # ---- 参数与截断 ----

    @staticmethod
    def _chat_options(model: ResolvedModel, override: Mapping[str, Any] | None) -> ChatOptions:
        from app.infra.gateway.options import build_chat_options

        return build_chat_options(model, override)

    @staticmethod
    def _options_json(opt: ChatOptions) -> str:
        from app.infra.gateway.options import chat_options_json

        return chat_options_json(opt)

    @staticmethod
    def _truncate(
        messages: Sequence[Message | Mapping[str, Any]],
        model: ResolvedModel,
        adapter: ProviderAdapter,
    ) -> list[Message | Mapping[str, Any]]:
        """llama.cpp/云端上下文由服务端启动参数固定，按注册 context 做输入截断保护。"""
        if adapter.type == "ollama" or not model.context or not messages:
            return list(messages)
        budget = int(model.context * 0.9)
        total = sum(
            _estimate_tokens(item.content if isinstance(item, Message) else str(item.get("content", "")))
            + _MESSAGE_OVERHEAD_TOKENS
            for item in messages
        )
        if total <= budget:
            return list(messages)
        kept: list[Message | Mapping[str, Any]] = []
        remaining = budget
        for item in reversed(list(messages)):
            content = item.content if isinstance(item, Message) else str(item.get("content", ""))
            cost = _estimate_tokens(content) + _MESSAGE_OVERHEAD_TOKENS
            if kept and cost > remaining:
                break
            kept.insert(0, item)
            remaining -= cost
        if not kept:
            kept = [messages[-1]]
        logger.debug(
            "model_context_truncated",
            extra={
                "event": "model_context_truncated",
                "model": model.key,
                "context": model.context,
                "estimated_tokens": total,
            },
        )
        return kept

    # ---- 调用入口（P8：时间戳 + attempt + preview + CancelledError） ----

    @staticmethod
    def _normalize_messages(
        messages: Sequence[Message | Mapping[str, Any]],
    ) -> list[Message | Mapping[str, Any]]:
        return [
            item if isinstance(item, Message) else Message.model_validate(dict(item))
            for item in messages
        ]

    # ---- complete（非流式） ----

    async def complete(
        self,
        target: str,
        messages: Sequence[Message | Mapping[str, Any]],
        *,
        json: bool = False,
        timeout_s: float = 60.0,
        options_override: Mapping[str, Any] | None = None,
    ) -> ModelOutput:
        """非流式调用；按锚点 fallback 链依次尝试（P8：完整日志 + 取消）。"""
        call_id = self.recorder.generate_call_id()
        ctx = get_current_context() or CallContext(call_id=call_id)
        chain = await self._chain(target)
        normalized = self._normalize_messages(messages)
        last_error: Exception | None = None
        prompt_preview = _prompt_preview(normalized)

        for index, (model, adapter) in enumerate(chain):
            attempt = index + 1
            lane = self.lanes.get_or_create(model.provider_key, provider_type=adapter.type)
            chat_opt = self._chat_options(model, options_override)
            call_started = time.monotonic()
            ts_queued = utcnow_iso()  # P8：入队时刻

            try:
                from app.services.quota import authorize_candidate

                await authorize_candidate(ctx, model)
                lane.check()
                acquire_start = time.monotonic()
                req = CallRequest(
                    req_id=call_id,
                    priority=ctx.priority,
                    queue_timeout_s=3600.0,
                    ctx=ctx,  # P8：把来源元数据交给队列
                )
                await lane.acquire(req)
                queue_waited_ms = int((time.monotonic() - acquire_start) * 1000)
                ts_started = utcnow_iso()  # P8：拿到执行权时刻
                lane.bind_task(call_id, asyncio.current_task())  # P8：绑定当前任务供取消
            except ApiError as exc:
                await self._record_finish(
                    call_id, ctx, target, model, adapter, "chat", "budget_rejected",
                    exc, None, None, None, 0,
                    ts_queued=ts_queued, ts_started=None,
                    attempt=attempt, prompt_preview=prompt_preview,
                    options_json=self._options_json(chat_opt),
                )
                raise
            except CallCancelled as exc:
                # P8：排队中被显式取消
                logger.debug(
                    "model_call_cancelled_queue",
                    extra={"event": "model_call_cancelled_queue", "model": model.key, "req_id": call_id},
                )
                await self._record_finish(
                    call_id, ctx, target, model, adapter, "chat", "cancelled",
                    exc, None, None, None, queue_waited_ms=0,
                    ts_queued=ts_queued, ts_started=None,
                    attempt=attempt, prompt_preview=prompt_preview,
                    options_json=self._options_json(chat_opt),
                )
                raise exc
            except BreakerOpen as exc:
                logger.debug("model_breaker_open", extra={"event": "model_breaker_open", "model": model.key})
                await self._record_finish(
                    call_id, ctx, target, model, adapter, "chat", "breaker_open",
                    None, None, None, None, queue_waited_ms=0,
                    ts_queued=ts_queued, ts_started=None,
                    attempt=attempt, prompt_preview=prompt_preview,
                    options_json=self._options_json(chat_opt),
                )
                last_error = exc
                continue
            except QueueTimeout as exc:
                logger.debug("model_queue_timeout", extra={"event": "model_queue_timeout", "model": model.key})
                await self._record_finish(
                    call_id, ctx, target, model, adapter, "chat", "queue_timeout",
                    None, None, None, None, queue_waited_ms=0,
                    ts_queued=ts_queued, ts_started=None,
                    attempt=attempt, prompt_preview=prompt_preview,
                    options_json=self._options_json(chat_opt),
                )
                last_error = exc
                continue
            except QueueOverflow as exc:
                logger.debug("model_queue_overflow", extra={"event": "model_queue_overflow", "model": model.key})
                await self._record_finish(
                    call_id, ctx, target, model, adapter, "chat", "queue_overflow",
                    None, None, None, None, queue_waited_ms=0,
                    ts_queued=ts_queued, ts_started=None,
                    attempt=attempt, prompt_preview=prompt_preview,
                    options_json=self._options_json(chat_opt),
                )
                raise exc  # 队列满直接失败，不 fallback

            try:
                await self.warmup.ensure_loaded(model, adapter)
                output = await adapter.chat(
                    model.model_id,
                    self._truncate(normalized, model, adapter),
                    options=chat_opt,
                    json_mode=json,
                    timeout_s=min(timeout_s, model.timeout_s) if model.timeout_s else timeout_s,
                )
            except asyncio.CancelledError:
                # P8：在途被显式取消（来自 lane.cancel 或用户 cancel_task）
                lane.release(call_id, success=False)
                await self._record_finish(
                    call_id, ctx, target, model, adapter, "chat", "cancelled",
                    asyncio.CancelledError(), None, None, None,
                    queue_waited_ms, ts_queued=ts_queued, ts_started=ts_started,
                    attempt=attempt, prompt_preview=prompt_preview,
                    options_json=self._options_json(chat_opt),
                )
                raise
            except ClientError:
                # 4xx 属于调用方不可恢复的错误，直接上抛前必须释放 lane 槽位，
                # 否则 max_concurrency=1 的本地 Provider 会永久卡死后续请求。
                lane.release(call_id, success=False)
                await self._record_finish(
                    call_id, ctx, target, model, adapter, "chat",
                    "client_error", None, None, None, None, queue_waited_ms,
                    ts_queued=ts_queued, ts_started=ts_started,
                    attempt=attempt, prompt_preview=prompt_preview,
                    options_json=self._options_json(chat_opt),
                )
                raise
            except (NetworkError, ServerError, Exception) as exc:
                lane.release(call_id, success=False)
                await self._record_finish(
                    call_id, ctx, target, model, adapter, "chat",
                    "error", exc, None, None, None, queue_waited_ms,
                    ts_queued=ts_queued, ts_started=ts_started,
                    attempt=attempt, prompt_preview=prompt_preview,
                    options_json=self._options_json(chat_opt),
                )
                if isinstance(exc, (NetworkError, ServerError)):
                    last_error = exc
                    logger.debug(
                        "model_fallback",
                        extra={
                            "event": "model_fallback",
                            "model": model.key,
                            "provider": model.provider_key,
                            "error_type": type(exc).__name__,
                            "attempt": attempt,
                        },
                    )
                    continue
                raise exc
            else:
                duration_ms = int((time.monotonic() - call_started) * 1000)
                tokens_per_sec = (
                    output.completion_tokens / (duration_ms / 1000)
                    if duration_ms > 0 and output.completion_tokens > 0
                    else None
                )
                self.stats.record(output.prompt_tokens, output.completion_tokens)
                lane.release(call_id, success=True)
                await self._record_finish(
                    call_id, ctx, target, model, adapter, "chat", "ok", None,
                    output.prompt_tokens, output.completion_tokens, tokens_per_sec,
                    queue_waited_ms, ts_queued=ts_queued, ts_started=ts_started,
                    attempt=attempt, duration_ms=duration_ms,
                    ttft_ms=None, prompt_preview=prompt_preview,
                    output_preview=output.text[:_PREVIEW_CHARS],
                    options_json=self._options_json(chat_opt),
                    usage_estimated=output.usage_estimated,
                )
                return output

        raise last_error or ModelNotRegistered(target)

    # ---- stream（流式） ----

    async def stream(
        self,
        target: str,
        messages: Sequence[Message | Mapping[str, Any]],
        *,
        timeout_s: float = 60.0,
        options_override: Mapping[str, Any] | None = None,
    ) -> AsyncIterator[TokenDelta]:
        """流式调用（P8：完整日志 + 取消）。

        注意：流式在 acquire 之后才打开迭代器；release 在 finally 中执行，
        保证整个生成期间持有 Lane。
        """
        call_id = self.recorder.generate_call_id()
        ctx = get_current_context() or CallContext(call_id=call_id)
        chain = await self._chain(target)
        normalized = self._normalize_messages(messages)
        last_error: Exception | None = None
        prompt_preview = _prompt_preview(normalized)

        for index, (model, adapter) in enumerate(chain):
            attempt = index + 1
            call_started = time.monotonic()
            ttft_ms: int | None = None
            ts_queued = utcnow_iso()

            lane = self.lanes.get_or_create(model.provider_key, provider_type=adapter.type)
            chat_opt = self._chat_options(model, options_override)

            try:
                from app.services.quota import authorize_candidate

                await authorize_candidate(ctx, model)
                lane.check()
                acquire_start = time.monotonic()
                req = CallRequest(
                    req_id=call_id,
                    priority=ctx.priority,
                    queue_timeout_s=3600.0,
                    ctx=ctx,
                )
                await lane.acquire(req)
                queue_waited_ms = int((time.monotonic() - acquire_start) * 1000)
                ts_started = utcnow_iso()
                lane.bind_task(call_id, asyncio.current_task())
            except ApiError as exc:
                await self._record_finish(
                    call_id, ctx, target, model, adapter, "stream", "budget_rejected",
                    exc, None, None, None, 0,
                    ts_queued=ts_queued, ts_started=None,
                    attempt=attempt, prompt_preview=prompt_preview,
                    options_json=self._options_json(chat_opt),
                )
                raise
            except CallCancelled as exc:
                logger.debug(
                    "model_call_cancelled_queue_stream",
                    extra={"event": "model_call_cancelled_queue", "model": model.key, "req_id": call_id},
                )
                await self._record_finish(
                    call_id, ctx, target, model, adapter, "stream", "cancelled",
                    exc, None, None, None, queue_waited_ms=0,
                    ts_queued=ts_queued, ts_started=None,
                    attempt=attempt, prompt_preview=prompt_preview,
                    options_json=self._options_json(chat_opt),
                )
                raise exc
            except (BreakerOpen, QueueTimeout, QueueOverflow) as exc:
                lane.release(call_id, success=False)
                await self._record_finish(
                    call_id, ctx, target, model, adapter, "stream",
                    type(exc).__name__.lower(), exc, None, None, None,
                    queue_waited_ms=0, ts_queued=ts_queued, ts_started=None,
                    attempt=attempt, prompt_preview=prompt_preview,
                    options_json=self._options_json(chat_opt),
                )
                if isinstance(exc, QueueOverflow):
                    raise
                last_error = exc
                continue

            yielded = False
            prompt_tokens = 0
            completion_tokens = 0
            usage_received = False
            output_parts: list[str] = []
            try:
                await self.warmup.ensure_loaded(model, adapter)
                async for delta in adapter.stream(
                    model.model_id,
                    self._truncate(normalized, model, adapter),
                    options=chat_opt,
                    timeout_s=min(timeout_s, model.timeout_s) if model.timeout_s else timeout_s,
                ):
                    yielded = True
                    if ttft_ms is None:
                        ttft_ms = int((time.monotonic() - call_started) * 1000)
                    prompt_tokens = delta.prompt_tokens or prompt_tokens
                    completion_tokens = delta.completion_tokens or completion_tokens
                    if delta.usage_received:
                        usage_received = True
                    if delta.delta:
                        output_parts.append(delta.delta)
                    yield delta
            except asyncio.CancelledError:
                # P8：在途取消
                lane.release(call_id, success=False)
                await self._record_finish(
                    call_id, ctx, target, model, adapter, "stream", "cancelled",
                    asyncio.CancelledError(), prompt_tokens, completion_tokens, None,
                    queue_waited_ms, ts_queued=ts_queued, ts_started=ts_started,
                    attempt=attempt, ttft_ms=ttft_ms, prompt_preview=prompt_preview,
                    output_preview="".join(output_parts)[:_PREVIEW_CHARS],
                    options_json=self._options_json(chat_opt),
                    usage_estimated=not usage_received,
                )
                raise
            except ClientError:
                lane.release(call_id, success=False)
                await self._record_finish(
                    call_id, ctx, target, model, adapter, "stream",
                    "error", None, prompt_tokens, completion_tokens, None,
                    queue_waited_ms, ts_queued=ts_queued, ts_started=ts_started,
                    attempt=attempt, ttft_ms=ttft_ms, prompt_preview=prompt_preview,
                    output_preview="".join(output_parts)[:_PREVIEW_CHARS],
                    options_json=self._options_json(chat_opt),
                    usage_estimated=not usage_received,
                )
                raise
            except (NetworkError, ServerError) as exc:
                lane.release(call_id, success=False)
                if yielded:
                    await self._record_finish(
                        call_id, ctx, target, model, adapter, "stream",
                        "error", exc, prompt_tokens, completion_tokens, None,
                        queue_waited_ms, ts_queued=ts_queued, ts_started=ts_started,
                        attempt=attempt, ttft_ms=ttft_ms, prompt_preview=prompt_preview,
                        output_preview="".join(output_parts)[:_PREVIEW_CHARS],
                        options_json=self._options_json(chat_opt),
                        usage_estimated=not usage_received,
                    )
                    raise
                last_error = exc
                logger.debug(
                    "model_fallback_stream",
                    extra={
                        "event": "model_fallback_stream",
                        "model": model.key,
                        "provider": model.provider_key,
                        "error_type": type(exc).__name__,
                        "attempt": attempt,
                    },
                )
                continue
            else:
                # 成功
                duration_ms = int((time.monotonic() - call_started) * 1000)
                tokens_per_sec = (
                    completion_tokens / (duration_ms / 1000)
                    if duration_ms > 0 and completion_tokens > 0
                    else None
                )
                self.stats.record(prompt_tokens, completion_tokens)
                lane.release(call_id, success=True)
                await self._record_finish(
                    call_id, ctx, target, model, adapter, "stream", "ok", None,
                    prompt_tokens, completion_tokens, tokens_per_sec,
                    queue_waited_ms, ts_queued=ts_queued, ts_started=ts_started,
                    attempt=attempt, duration_ms=duration_ms, ttft_ms=ttft_ms,
                    prompt_preview=prompt_preview,
                    output_preview="".join(output_parts)[:_PREVIEW_CHARS],
                    options_json=self._options_json(chat_opt),
                    usage_estimated=not usage_received,
                )
                return

        raise last_error or ModelNotRegistered(target)

    # ---- complete_json ----

    async def complete_json(
        self,
        target: str,
        messages: Sequence[Message | Mapping[str, Any]],
        schema: type[T],
        *,
        timeout_s: float = 60.0,
        options_override: Mapping[str, Any] | None = None,
    ) -> T:
        """结构化 JSON 调用：校验失败补一次修正提示，仍失败抛 OutputValidationError。"""
        base = self._normalize_messages(messages)
        for attempt in (1, 2):
            output = await self.complete(
                target,
                base,
                json=True,
                timeout_s=timeout_s,
                options_override=options_override,
            )
            try:
                return self.verifier.verify_json(output.text, schema)
            except OutputValidationError:
                if attempt == 2:
                    break
                base = [
                    *base,
                    Message(role="assistant", content=output.text),
                    Message(role="user", content="输出必须是合法 JSON，请修正。"),
                ]
        raise OutputValidationError("结构化输出两次校验失败")

    # ---- embed ----

    async def embed(
        self,
        target: str,
        texts: list[str] | str,
        *,
        timeout_s: float = 60.0,
    ) -> list[list[float]]:
        """向量化（P8：完整日志 + 取消）。"""
        call_id = self.recorder.generate_call_id()
        ctx = get_current_context() or CallContext(call_id=call_id)
        chain = await self._chain(target)
        payload = [texts] if isinstance(texts, str) else texts
        last_error: Exception | None = None

        for index, (model, adapter) in enumerate(chain):
            attempt = index + 1
            call_started = time.monotonic()
            ts_queued = utcnow_iso()
            usage_estimated = True

            lane = self.lanes.get_or_create(model.provider_key, provider_type=adapter.type)

            try:
                lane.check()
                acquire_start = time.monotonic()
                req = CallRequest(
                    req_id=call_id,
                    priority=ctx.priority,
                    queue_timeout_s=3600.0,
                    ctx=ctx,
                )
                await lane.acquire(req)
                queue_waited_ms = int((time.monotonic() - acquire_start) * 1000)
                ts_started = utcnow_iso()
                lane.bind_task(call_id, asyncio.current_task())
            except CallCancelled as exc:
                logger.debug(
                    "model_call_cancelled_queue_embed",
                    extra={"event": "model_call_cancelled_queue", "model": model.key, "req_id": call_id},
                )
                await self._record_finish(
                    call_id, ctx, target, model, adapter, "embed", "cancelled",
                    exc, None, None, None, queue_waited_ms=0,
                    ts_queued=ts_queued, ts_started=None,
                    attempt=attempt, batch_size=len(payload),
                )
                raise exc
            except (BreakerOpen, QueueTimeout, QueueOverflow) as exc:
                lane.release(call_id, success=False)
                await self._record_finish(
                    call_id, ctx, target, model, adapter, "embed",
                    type(exc).__name__.lower(), exc, None, None, None,
                    queue_waited_ms=0, ts_queued=ts_queued, ts_started=None,
                    attempt=attempt, batch_size=len(payload),
                )
                if isinstance(exc, QueueOverflow):
                    raise
                last_error = exc
                continue

            try:
                await self.warmup.ensure_loaded(model, adapter)
                result = await adapter.embed(
                    model.model_id,
                    payload,
                    timeout_s=min(timeout_s, model.timeout_s) if model.timeout_s else timeout_s,
                )
                usage_estimated = bool(getattr(result, "usage_estimated", True))
            except asyncio.CancelledError:
                lane.release(call_id, success=False)
                await self._record_finish(
                    call_id, ctx, target, model, adapter, "embed", "cancelled",
                    asyncio.CancelledError(), None, None, None,
                    queue_waited_ms, ts_queued=ts_queued, ts_started=ts_started,
                    attempt=attempt, batch_size=len(payload),
                    usage_estimated=usage_estimated,
                )
                raise
            except ClientError:
                # 4xx 属于调用方不可恢复的错误，直接上抛前必须释放 lane 槽位，
                # 否则 max_concurrency=1 的本地 Provider 会永久卡死后续请求。
                lane.release(call_id, success=False)
                await self._record_finish(
                    call_id, ctx, target, model, adapter, "embed",
                    "client_error", None, None, None, None,
                    queue_waited_ms, ts_queued=ts_queued, ts_started=ts_started,
                    attempt=attempt, batch_size=len(payload),
                    usage_estimated=usage_estimated,
                )
                raise
            except (NetworkError, ServerError, Exception) as exc:
                lane.release(call_id, success=False)
                await self._record_finish(
                    call_id, ctx, target, model, adapter, "embed",
                    "error", exc, None, None, None,
                    queue_waited_ms, ts_queued=ts_queued, ts_started=ts_started,
                    attempt=attempt, batch_size=len(payload),
                    usage_estimated=usage_estimated,
                )
                if isinstance(exc, (NetworkError, ServerError)):
                    last_error = exc
                    logger.debug(
                        "model_fallback_embed",
                        extra={
                            "event": "model_fallback_embed",
                            "model": model.key,
                            "provider": model.provider_key,
                            "error_type": type(exc).__name__,
                            "attempt": attempt,
                        },
                    )
                    continue
                raise exc
            else:
                duration_ms = int((time.monotonic() - call_started) * 1000)
                tokens_per_sec = (
                    result.prompt_tokens / (duration_ms / 1000)
                    if duration_ms > 0 and result.prompt_tokens > 0
                    else None
                )
                self.stats.record(result.prompt_tokens, 0)
                lane.release(call_id, success=True)
                await self._record_finish(
                    call_id, ctx, target, model, adapter, "embed", "ok", None,
                    result.prompt_tokens, 0, tokens_per_sec,
                    queue_waited_ms, ts_queued=ts_queued, ts_started=ts_started,
                    attempt=attempt, duration_ms=duration_ms,
                    batch_size=len(payload), usage_estimated=usage_estimated,
                )
                return result.embeddings

        raise last_error or ModelNotRegistered(target)

    # ---- decision（意图识别，走 Gateway 统一链路） ----

    async def decision(
        self,
        target: str,
        state: str,
        *,
        labels: dict[str, str] | None = None,
        timeout_s: float = 120.0,
        options_override: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """通过 Gateway 执行意图识别（systemone 优先 → chat JSON 降级）。

        systemone 路径仅 Ollama adapter 支持；任何 Provider 都走 chat JSON fallback。
        所有调用统一进入 Lane 排队、熔断与 CallRecorder 日志，decision 调用可在
        model_call_log 中按 ``source=router`` 查询。

        labels 为 None 时使用内置 intent_router.INTENT_CRITERIA 八类。
        返回 {"intent": str, "confidence": float, "probabilities": dict, "fallback": bool,
             "_path": str}，_path 为 systemone / chat_fallback / chat_fallback_invalid。
        """
        from app.infra import intent_router
        from app.infra.gateway.context import CallContext, Priority, CallSource, use_call_context
        from app.infra.gateway.lane import BreakerOpen, CallCancelled, CallRequest, QueueOverflow, QueueTimeout
        from app.infra.providers.base import NetworkError, ServerError

        criteria = labels or dict(intent_router.INTENT_CRITERIA)
        chat_options = options_override or {"num_ctx": 4096, "num_predict": 64, "temperature": 0.0}
        ctx = CallContext(
            call_id=self.recorder.generate_call_id(),
            source="router",
            priority=Priority.SYSTEM,
        )

        async def _try_systemone() -> dict[str, Any] | None:
            """尝试 Ollama systemone；成功返回解析结果，None 代表降级。"""
            try:
                chain = await self._chain(target)
            except Exception:  # noqa: BLE001
                return None
            model, adapter = chain[0]
            if not hasattr(adapter, "systemone"):
                return None  # 非 Ollama adapter → 直接降级
            call_started = time.perf_counter()
            lane = self.lanes.get_or_create(model.provider_key, provider_type=adapter.type)
            try:
                lane.check()
                req = CallRequest(
                    req_id=ctx.call_id,
                    priority=ctx.priority,
                    queue_timeout_s=600.0,
                    ctx=ctx,
                )
                await lane.acquire(req)
            except (BreakerOpen, QueueTimeout, QueueOverflow, CallCancelled):
                logger.debug("gateway_decision_systemone_lane_busy fallback_chat")
                return None
            try:
                await self.warmup.ensure_loaded(model, adapter)
                with use_call_context(ctx):
                    raw = await adapter.systemone(
                        model.model_id,
                        state=state,
                        questions={
                            "intent": {
                                "type": "choice",
                                "instructions": "判断用户输入的意图类别",
                                "criteria": dict(criteria),
                            }
                        },
                        timeout_s=timeout_s,
                    )
                if "_fallback" in raw:
                    return None  # 404/405 → 降级 chat
                choice = raw.get("answers", {}).get("intent")
                parsed = intent_router._parse_result(choice, path="systemone")
                if parsed is not None:
                    lane.release(ctx.call_id, success=True)
                    parsed["_path"] = "systemone"
                    logger.info(
                        "gateway_decision_systemone_ok model=%s", model.key,
                        extra={"event": "gateway_decision", "model": model.key, "path": "systemone"},
                    )
                    return parsed
                # systemone 返回格式不合法 → 继续降级 chat
                lane.release(ctx.call_id, success=False)
                return None
            except Exception:  # noqa: BLE001 - 任何异常都降级
                lane.release(ctx.call_id, success=False)
                logger.debug("gateway_decision_systemone_failed fallback_chat", exc_info=True)
                return None

        # ---- 1) 优先 systemone ----
        result = await _try_systemone()
        if result is not None:
            return result

        # ---- 2) chat JSON fallback（任何 Provider 都支持，走 complete 链路） ----
        system_prompt = (
            "你是意图分类器，只做分类，不回答用户问题。\n"
            "只输出一个 JSON 对象：{\"intent\": \"<类别>\", \"confidence\": 0.0~1.0, \"probabilities\": {每个类别: 概率}}，不要解释。\n"
            "类别与含义："
            + "；".join(f"{key}={text}" for key, text in criteria.items())
        )
        messages = [
            Message(role="system", content=system_prompt),
            Message(role="user", content=state),
        ]
        try:
            with use_call_context(ctx):
                output = await self.complete(
                    target,
                    messages,
                    json=True,
                    timeout_s=timeout_s,
                    options_override=chat_options,
                )
            parsed = intent_router._parse_result(output.text, path="chat")
            if parsed is not None:
                parsed["_path"] = "chat_fallback"
                return parsed
            safe = dict(intent_router._SAFE_DEFAULT)
            safe["_path"] = "chat_fallback_invalid"
            return safe
        except Exception:  # noqa: BLE001 - 网络/熔断等 → 安全默认
            logger.warning("gateway_decision_chat_failed fallback_safe_default", exc_info=True)
            safe = dict(intent_router._SAFE_DEFAULT)
            safe["_path"] = "chat_fallback_error"
            return safe

    # ---- 生命周期与统计 ----

    async def ensure_loaded(self, target: str) -> None:
        chain = await self._chain(target)
        model, adapter = chain[0]
        await self.warmup.ensure_loaded(model, adapter)

    async def unload(self, target: str) -> None:
        chain = await self._chain(target)
        model, adapter = chain[0]
        await self.warmup.unload(model, adapter)

    def token_stats(self) -> dict[str, int]:
        """{prompt, completion, total}"""
        return self.stats.snapshot()

    # ---- 内部记录（P8：完整时间戳 / attempt / preview / options） ----

    async def _record_finish(
        self,
        call_id: str,
        ctx: CallContext,
        target: str,
        model: ResolvedModel,
        adapter: ProviderAdapter,
        op: str,
        status: str,
        error: Exception | None,
        prompt_tokens: int | None,
        completion_tokens: int | None,
        tokens_per_sec: float | None,
        queue_waited_ms: int,
        *,
        ts_queued: str,
        ts_started: str | None,
        attempt: int = 1,
        duration_ms: int | None = None,
        ttft_ms: int | None = None,
        batch_size: int | None = None,
        prompt_preview: str = "",
        output_preview: str = "",
        options_json: str = "",
        usage_estimated: bool | None = None,
    ) -> None:
        from app.infra.gateway.call_log import build_call_record

        record, detail, _log_call_id = build_call_record(
            call_id=call_id,
            ctx=ctx,
            target=target,
            model=model,
            op=op,
            status=status,
            error=error,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            tokens_per_sec=tokens_per_sec,
            queue_waited_ms=queue_waited_ms,
            ts_queued=ts_queued,
            ts_started=ts_started,
            attempt=attempt,
            duration_ms=duration_ms,
            ttft_ms=ttft_ms,
            batch_size=batch_size,
            prompt_preview=prompt_preview,
            output_preview=output_preview,
            options_json=options_json,
            usage_estimated=usage_estimated,
        )
        await self.recorder.record_call(record, detail)
