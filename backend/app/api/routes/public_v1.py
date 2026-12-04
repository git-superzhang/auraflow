"""OpenAI 兼容公共网关（P3）。

可信内网调用方使用 API Key；模型网关继续负责 Provider Lane、fallback 与调用日志。
"""

from __future__ import annotations

import asyncio
import base64
import json
import struct
import time
from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.api.deps import require_api_key
from app.api.public_protocol import call_context, error_from_api, openai_error, request_id, use_call_context
from app.db import repo
from app.infra.model_types import Message
from app.services import quota
from app.services.api_keys import ApiKeyPrincipal

router = APIRouter(prefix="/v1", tags=["public_v1"])


class ChatCompletionsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: str
    messages: list[dict[str, Any]]
    stream: bool = False
    stream_options: dict[str, Any] | None = None
    temperature: float | None = None
    max_tokens: int | None = None
    top_p: float | None = Field(default=None, ge=0, le=1)
    stop: str | list[str] | None = None
    response_format: dict[str, Any] | None = None
    tools: list[dict[str, Any]] | None = None
    tool_choice: Any | None = None

    @model_validator(mode="after")
    def _validate_stream_options(self):
        if self.stream_options is not None:
            unsupported = set(self.stream_options) - {"include_usage"}
            if unsupported:
                raise ValueError(
                    f"stream_options 仅支持 include_usage；未实现: {', '.join(sorted(unsupported))}"
                )
        return self


class EmbeddingsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: str
    input: str | list[str] | list[int] | list[list[int]]
    encoding_format: Literal["float", "base64"] = "float"


def _messages_to_app(messages: list[dict[str, Any]]) -> list[Message]:
    """校验公共聊天消息；多模态内容和流式 tool_calls 暂不开放。"""
    if not messages:
        raise ValueError("messages 不能为空")
    supported = []
    for index, item in enumerate(messages):
        role = item.get("role")
        if role not in {"system", "user", "assistant", "tool"}:
            raise ValueError(f"messages[{index}].role 不受支持")
        content = item.get("content")
        if role == "tool":
            if not isinstance(content, str) or not item.get("tool_call_id"):
                raise ValueError("tool 消息必须包含字符串 content 和 tool_call_id")
        elif not isinstance(content, str) and not (role == "assistant" and content is None):
            raise ValueError(f"messages[{index}].content 仅支持字符串；多模态内容尚未开放")
        if item.get("tool_calls") is not None and role != "assistant":
            raise ValueError("只有 assistant 消息可以包含 tool_calls")
        supported.append(Message.model_validate(item))
    return supported


def _options(body: ChatCompletionsRequest) -> dict[str, Any]:
    options: dict[str, Any] = {}
    for name in ("temperature", "max_tokens", "top_p", "stop", "response_format", "tools", "tool_choice"):
        value = getattr(body, name)
        if value is not None:
            options[name] = value
    return options


def _usage(output: Any) -> dict[str, int]:
    prompt = int(getattr(output, "prompt_tokens", 0) or 0)
    completion = int(getattr(output, "completion_tokens", 0) or 0)
    return {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion}


@router.get("/models")
async def list_models(
    request: Request,
    principal: ApiKeyPrincipal = Depends(require_api_key),
) -> dict:
    principal.authorize("models:read")
    registered = await repo.list_registered_models()
    providers = {
        provider.id: provider
        for provider in await repo.list_model_providers()
        if provider.enabled
    }
    data = []
    for model in registered:
        provider = providers.get(model.provider_id)
        if not model.enabled or provider is None:
            continue
        if principal.allowed_models and model.key not in principal.allowed_models:
            continue
        data.append({
            "id": model.key,
            "object": "model",
            "created": 0,
            "owned_by": provider.key,
        })
    return {"object": "list", "data": data}


@router.post("/chat/completions", response_model=None)
async def chat_completions(
    body: ChatCompletionsRequest,
    request: Request,
    principal: ApiKeyPrincipal = Depends(require_api_key),
):
    req_id = request_id(request)
    started = time.monotonic()
    status_code = 200
    error_code = None
    lease = None
    ctx = call_context(request, principal)
    try:
        principal.authorize("chat:write")
        principal.authorize_model(body.model)
        messages = _messages_to_app(body.messages)
        options = _options(body)
        if body.stream and options.get("tools"):
            raise ValueError("流式 tool_calls 尚未开放；请使用非流式 tools 调用")
        lease = await quota.acquire(principal, body.max_tokens or 0)
        gateway = request.app.state.model_gateway
        if body.stream:
            include_usage = bool((body.stream_options or {}).get("include_usage", True))
            response = StreamingResponse(
                _stream_chat_with_lease(
                    request, gateway, body.model, messages, options, ctx, principal,
                    req_id, include_usage, lease, started,
                ),
                media_type="text/event-stream",
                headers={
                    "X-AuraFlow-Request-Id": req_id,
                    "X-AuraFlow-Registry-Model": body.model,
                },
            )
            status_code = 200
            return response

        with use_call_context(ctx):
            output = await gateway.complete(body.model, messages, options_override=options)
        usage = _usage(output)
        actual_model = getattr(output, "model", None) or body.model
        tool_calls = [
            call.model_dump(exclude_none=True)
            for call in getattr(output, "tool_calls", [])
        ]
        message: dict[str, Any] = {"role": "assistant", "content": output.text or None}
        if tool_calls:
            message["tool_calls"] = tool_calls
        result = {
            "id": f"chatcmpl-{req_id}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": actual_model,
            "choices": [{
                "index": 0,
                "message": message,
                "finish_reason": "tool_calls" if tool_calls else "stop",
            }],
            "usage": usage,
        }
        tokens, amount, estimated = await quota.sync_call_usage(principal, req_id)
        await quota.record_request(
            principal, operation="chat.completions", status_code=200,
            elapsed_ms=int((time.monotonic() - started) * 1000), request_id=req_id,
            tokens=tokens or usage["total_tokens"], amount=amount, estimated=estimated,
            registry_key=actual_model,
        )
        return result
    except ValueError as exc:
        status_code, error_code = 400, "validation_error"
        return openai_error(str(exc), code=error_code, status_code=400, req_id=req_id)
    except Exception as exc:
        from app.api.errors import ApiError

        if isinstance(exc, ApiError):
            status_code, error_code = exc.status_code, exc.code
            return error_from_api(exc, req_id)
        status_code, error_code = 502, "model_upstream_error"
        if lease is not None:
            await lease.release()
        await quota.record_request(
            principal, operation="chat.completions", status_code=status_code,
            elapsed_ms=int((time.monotonic() - started) * 1000),
            request_id=req_id, error_code=error_code,
        )
        return openai_error(str(exc), code=error_code, status_code=502, req_id=req_id, error_type="upstream_error")
    finally:
        # 流式响应在生成器 finally 中释放和记账；此处不能提前释放。
        if lease is not None and not body.stream:
            await lease.release()


async def _stream_chat_with_lease(
    request: Request, gateway, model, messages, options, ctx, principal,
    req_id, include_usage, lease, started,
):
    chunk_id = f"chatcmpl-{req_id}"
    created = int(time.time())
    actual_model = model
    total_prompt = 0
    total_completion = 0
    emitted = False
    finish_reason = "stop"
    error_code = None
    status_code = 200
    disconnected = False

    def chunk(choices: list[dict[str, Any]], **extra: Any) -> str:
        payload: dict[str, Any] = {
            "id": chunk_id,
            "object": "chat.completion.chunk",
            "created": created,
            "model": actual_model,
            "choices": choices,
            **extra,
        }
        return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"

    try:
        with use_call_context(ctx):
            stream = gateway.stream(model, messages, options_override=options)
            try:
                async for delta in stream:
                    if await request.is_disconnected():
                        disconnected = True
                        break
                    total_prompt = max(total_prompt, int(getattr(delta, "prompt_tokens", 0) or 0))
                    # Provider 的 usage 通常在末条增量中给出累计值；与网关一致取最大值。
                    total_completion = max(
                        total_completion, int(getattr(delta, "completion_tokens", 0) or 0)
                    )
                    actual_model = getattr(delta, "model", None) or actual_model
                    finish_reason = getattr(delta, "finish_reason", None) or finish_reason
                    if not emitted:
                        yield chunk([{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}])
                        emitted = True
                    if delta.delta:
                        yield chunk([{
                            "index": 0,
                            "delta": {"content": delta.delta},
                            "finish_reason": None,
                        }])
            finally:
                # 客户端断开或提前 break 时立即关闭上游生成器，释放 Lane。
                aclose = getattr(stream, "aclose", None)
                if aclose is not None:
                    await aclose()

        if disconnected:
            error_code = "client_disconnected"
            status_code = 499
            return
        yield chunk([{"index": 0, "delta": {}, "finish_reason": finish_reason}])
        if include_usage:
            usage = {
                "prompt_tokens": total_prompt,
                "completion_tokens": total_completion,
                "total_tokens": total_prompt + total_completion,
            }
            yield chunk([], usage=usage)
        yield "data: [DONE]\n\n"
    except asyncio.CancelledError:
        error_code = "client_disconnected"
        status_code = 499
        raise
    except Exception as exc:  # noqa: BLE001 - 流开始后只能发送错误事件
        error_code = getattr(exc, "code", "stream_interrupted")
        status_code = getattr(exc, "status_code", 502)
        if emitted:
            error_code = "stream_after_output"
        event = {
            "error": {
                "code": error_code,
                "message": str(exc),
                "request_id": req_id,
                "after_output": emitted,
            }
        }
        yield f"event: error\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
    finally:
        await lease.release()
        tokens, amount, estimated = await quota.sync_call_usage(principal, req_id)
        await quota.record_request(
            principal,
            operation="chat.completions.stream",
            status_code=status_code,
            elapsed_ms=int((time.monotonic() - started) * 1000),
            request_id=req_id,
            error_code=error_code,
            tokens=tokens or total_prompt + total_completion,
            amount=amount,
            estimated=estimated or not total_prompt,
            registry_key=actual_model,
        )


@router.post("/embeddings")
async def embeddings(
    body: EmbeddingsRequest,
    request: Request,
    principal: ApiKeyPrincipal = Depends(require_api_key),
):
    req_id = request_id(request)
    started = time.monotonic()
    try:
        principal.authorize("embeddings:write")
        principal.authorize_model(body.model)
        if isinstance(body.input, str):
            texts = [body.input]
        elif isinstance(body.input, list) and body.input and isinstance(body.input[0], str):
            texts = body.input
        else:
            return openai_error(
                "当前仅支持 string 或 string 数组；token 数组尚未开放",
                code="validation_error", status_code=400, req_id=req_id,
            )
        ctx = call_context(request, principal)
        lease = await quota.acquire(principal)
        try:
            with use_call_context(ctx):
                vectors = await request.app.state.model_gateway.embed(body.model, texts)
        finally:
            await lease.release()
        prompt_tokens = sum(len(text) for text in texts) // 4
        await quota.record_request(
            principal, operation="embeddings", status_code=200,
            elapsed_ms=int((time.monotonic() - started) * 1000), request_id=req_id,
            tokens=prompt_tokens, estimated=True, registry_key=body.model,
        )
        data = []
        for index, vector in enumerate(vectors):
            if body.encoding_format == "base64":
                # OpenAI 兼容格式：float32 小端数组的 base64。
                raw = struct.pack(f"<{len(vector)}f", *(float(value) for value in vector))
                embedding: Any = base64.b64encode(raw).decode("ascii")
            else:
                embedding = vector
            data.append({"object": "embedding", "index": index, "embedding": embedding})
        return {
            "object": "list",
            "data": data,
            "model": body.model,
            "usage": {"prompt_tokens": prompt_tokens, "total_tokens": prompt_tokens},
        }
    except Exception as exc:  # noqa: BLE001
        from app.api.errors import ApiError

        if isinstance(exc, ApiError):
            return error_from_api(exc, req_id)
        return openai_error(str(exc), code="model_upstream_error", status_code=502, req_id=req_id, error_type="upstream_error")
