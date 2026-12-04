"""OpenAI 兼容适配器（llama.cpp-server / 云端供应商共用）。

llama.cpp-server 的 `/v1/*` 本身就是 OpenAI 兼容协议，因此两类 Provider 共用本实现，
差别只在默认探活端点与鉴权是否必填：

- llamacpp：`GET /health` 探活，`api_key` 可选；
- openai_compat（云）：`GET /v1/models` 探活，`api_key` 必填。
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Mapping, Sequence
from typing import Any

import httpx

from app.infra.model_types import Message, ModelOutput, TokenDelta, ToolCall, ToolCallFunction
from app.infra.ollama_client import EmbedResult
from app.infra.providers.base import (
    ChatOptions,
    ClientError,
    ModelTimeoutError,
    NetworkError,
    ProviderCapabilities,
    ProviderError,
    ProviderModelRef,
    ProviderType,
    ServerError,
    message_dicts,
)

logger = logging.getLogger(__name__)

RETRY_MAX = 2
RETRY_BACKOFF_BASE = 1.0
RETRY_BACKOFF_MAX = 8.0
_ERROR_BODY_LIMIT = 500


def _error_for_status(status: int, body: str) -> Exception:
    detail = body[:_ERROR_BODY_LIMIT].strip()
    message = f"Provider HTTP {status}: {detail}"
    if status == 429 or status >= 500:
        return ServerError(message)
    return ClientError(message)


class OpenAICompatAdapter:
    """OpenAI 兼容协议适配器。"""

    def __init__(
        self,
        base_url: str,
        *,
        provider_type: ProviderType = "openai_compat",
        api_key: str | None = None,
        timeout_s: float = 60.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.type = provider_type
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout_s = timeout_s
        self.caps = ProviderCapabilities(
            chat=True,
            stream=True,
            embeddings=True,
            lifecycle=False,
            json_schema=False,
            list_models=True,
        )
        self._owns_client = client is None
        headers = {"Accept": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        self._client = client or httpx.AsyncClient(
            base_url=self.base_url, timeout=timeout_s, headers=headers
        )

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    # ---- HTTP 基础 ----

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}

    async def _request_json(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        timeout_s: float,
    ) -> dict[str, Any]:
        last_error: Exception | None = None
        for attempt in range(RETRY_MAX + 1):
            try:
                async with asyncio.timeout(timeout_s):
                    response = await self._client.request(
                        method,
                        path,
                        json=json_body,
                        headers=self._headers(),
                        timeout=timeout_s,
                    )
                if response.status_code >= 400:
                    raise _error_for_status(response.status_code, response.text)
                try:
                    data = response.json()
                except ValueError as exc:
                    raise ServerError(f"Provider 返回非法 JSON: {exc}") from exc
                return data if isinstance(data, dict) else {"data": data}
            except ClientError:
                raise
            except (ServerError, NetworkError) as exc:
                last_error = exc
            except (TimeoutError, httpx.HTTPError) as exc:
                last_error = NetworkError(f"Provider 请求失败: {exc}")
            if attempt < RETRY_MAX:
                delay = min(RETRY_BACKOFF_BASE * (2**attempt), RETRY_BACKOFF_MAX)
                logger.warning(
                    "provider_retry",
                    extra={
                        "event": "provider_retry",
                        "provider_type": self.type,
                        "error_type": type(last_error).__name__ if last_error else None,
                    },
                )
                await asyncio.sleep(delay)
        raise last_error or NetworkError("Provider 请求失败")

    # ---- 探活 / 候选 ----

    async def ping(self, *, timeout_s: float = 5.0) -> bool:
        path = "/health" if self.type == "llamacpp" else "/v1/models"
        try:
            await self._request_json("GET", path, timeout_s=timeout_s)
            return True
        except Exception:  # noqa: BLE001 - 探活失败统一返回 False
            if path == "/health":
                try:
                    await self._request_json("GET", "/v1/models", timeout_s=timeout_s)
                    return True
                except Exception:  # noqa: BLE001
                    return False
            return False

    async def list_models(self, *, timeout_s: float = 10.0) -> list[ProviderModelRef]:
        data = await self._request_json("GET", "/v1/models", timeout_s=timeout_s)
        items = data.get("data") or []
        result: list[ProviderModelRef] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            model_id = str(item.get("id") or "")
            if model_id:
                result.append(ProviderModelRef(model_id=model_id, display_name=model_id))
        return result

    # ---- 对话 ----

    @staticmethod
    def _chat_payload(
        model_id: str,
        messages: Sequence[Message | Mapping[str, Any]],
        options: ChatOptions | None,
        *,
        stream: bool,
        json_mode: bool,
        provider_type: str,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": model_id,
            "messages": message_dicts(messages),
            "stream": stream,
        }
        if options is not None:
            if options.temperature is not None:
                payload["temperature"] = options.temperature
            if options.max_tokens is not None:
                payload["max_tokens"] = options.max_tokens
            if options.top_p is not None:
                payload["top_p"] = options.top_p
            if options.stop:
                payload["stop"] = options.stop
            if options.response_format:
                payload["response_format"] = options.response_format
            if options.tools:
                payload["tools"] = options.tools
            if options.tool_choice is not None:
                payload["tool_choice"] = options.tool_choice
            # num_ctx / keep_alive 由服务端启动参数决定，请求级忽略
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        if stream and provider_type == "openai_compat":
            payload["stream_options"] = {"include_usage": True}
        # Provider-specific 额外参数（qwen enable_thinking / Anthropic budget_tokens 等）
        if options is not None and options.extra_body:
            for k, v in options.extra_body.items():
                payload[k] = v
        return payload

    async def chat(
        self,
        model_id: str,
        messages: Sequence[Message | Mapping[str, Any]],
        *,
        options: ChatOptions | None = None,
        json_mode: bool = False,
        timeout_s: float = 60.0,
    ) -> ModelOutput:
        payload = self._chat_payload(
            model_id,
            messages,
            options,
            stream=False,
            json_mode=json_mode,
            provider_type=self.type,
        )
        data = await self._request_json(
            "POST", "/v1/chat/completions", json_body=payload, timeout_s=timeout_s
        )
        choices = data.get("choices") or []
        message = (choices[0] or {}).get("message") if choices else {}
        usage = data.get("usage") or {}
        usage_estimated = not isinstance(usage, dict) or not usage
        tool_calls = []
        for call in (message or {}).get("tool_calls") or []:
            function = call.get("function") or {}
            tool_calls.append(ToolCall(
                id=str(call.get("id") or ""),
                type=str(call.get("type") or "function"),
                function=ToolCallFunction(
                    name=str(function.get("name") or ""),
                    arguments=function.get("arguments") or "{}",
                ),
            ))
        return ModelOutput(
            text=str((message or {}).get("content") or ""),
            thinking=str((message or {}).get("reasoning_content") or ""),
            prompt_tokens=int(usage.get("prompt_tokens") or 0),
            completion_tokens=int(usage.get("completion_tokens") or 0),
            usage_estimated=usage_estimated,
            model=str(data.get("model") or model_id),
            tool_calls=tool_calls,
        )

    async def _stream_impl(
        self,
        model_id: str,
        messages: Sequence[Message | Mapping[str, Any]],
        *,
        options: ChatOptions | None,
        json_mode: bool,
        timeout_s: float,
    ) -> AsyncIterator[TokenDelta]:
        payload = self._chat_payload(
            model_id,
            messages,
            options,
            stream=True,
            json_mode=json_mode,
            provider_type=self.type,
        )
        try:
            async with self._client.stream(
                "POST",
                "/v1/chat/completions",
                json=payload,
                headers=self._headers(),
                timeout=timeout_s,
            ) as response:
                if response.status_code >= 400:
                    body = (await response.aread()).decode("utf-8", errors="replace")
                    raise _error_for_status(response.status_code, body)
                async for line in response.aiter_lines():
                    line = line.strip()
                    if not line or line.startswith(":"):
                        continue
                    if line.startswith("data:"):
                        line = line[5:].strip()
                    if not line or line == "[DONE]":
                        continue
                    try:
                        data = json.loads(line)
                    except ValueError:
                        # 忽略非 JSON 心跳行
                        continue
                    usage = data.get("usage") or {}
                    choices = data.get("choices") or []
                    if not choices:
                        if usage:
                            yield TokenDelta(
                                delta="",
                                done=True,
                                prompt_tokens=int(usage.get("prompt_tokens") or 0),
                                completion_tokens=int(usage.get("completion_tokens") or 0),
                                usage_received=True,
                            )
                        continue
                    choice = choices[0] or {}
                    delta = choice.get("delta") or {}
                    yield TokenDelta(
                        delta=str(delta.get("content") or ""),
                        thinking=str(delta.get("reasoning_content") or ""),
                        done=False,
                        # 普通内容增量通常不带 usage；最终是否估算由网关按整流判断。
                        usage_received=False,
                        model=str(data.get("model") or model_id),
                        finish_reason=choice.get("finish_reason"),
                    )
        except (TimeoutError, httpx.TimeoutException) as exc:
            raise ModelTimeoutError(f"Provider 流式请求超时: {exc}") from exc
        except ProviderError:
            raise
        except httpx.HTTPError as exc:
            raise NetworkError(f"Provider 流式请求失败: {exc}") from exc

    def stream(
        self,
        model_id: str,
        messages: Sequence[Message | Mapping[str, Any]],
        *,
        options: ChatOptions | None = None,
        timeout_s: float = 60.0,
    ) -> AsyncIterator[TokenDelta]:
        return self._stream_impl(
            model_id,
            messages,
            options=options,
            json_mode=False,
            timeout_s=timeout_s,
        )

    # ---- Embedding ----

    async def embed(
        self,
        model_id: str,
        texts: list[str] | str,
        *,
        timeout_s: float = 60.0,
    ) -> EmbedResult:
        payload = {
            "model": model_id,
            "input": texts if isinstance(texts, list) else [texts],
        }
        data = await self._request_json(
            "POST", "/v1/embeddings", json_body=payload, timeout_s=timeout_s
        )
        items = data.get("data") or []
        ordered = sorted(
            (item for item in items if isinstance(item, dict)),
            key=lambda item: int(item.get("index") or 0),
        )
        usage = data.get("usage") or {}
        return EmbedResult(
            embeddings=[[float(v) for v in (item.get("embedding") or [])] for item in ordered],
            prompt_tokens=int(usage.get("prompt_tokens") or 0),
            usage_estimated=not usage,
        )
