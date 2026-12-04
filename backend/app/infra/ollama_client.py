"""Ollama HTTP 适配器（docs/03-模块/模型网关.md §3）。

只封装外部已部署 Ollama 的 HTTP 接口：`/api/chat`（流式/非流式/format=json）、
`/api/embed`、`/api/tags`，以及通过 `/api/generate` / `/api/embed` 触发的显式加载与卸载。
AuraFlow 不负责 Ollama 的部署与参数设置。
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.config import get_config
from app.infra.model_types import Message, ModelOutput, TokenDelta
from app.infra.providers.base import (
    ClientError,
    ModelTimeoutError,
    NetworkError,
    ProviderError,
    ServerError,
)

logger = logging.getLogger(__name__)

# 兼容旧代码：OllamaError 是 ProviderError 的别名
OllamaError = ProviderError

# 重试参数（docs/03-模块/模型网关.md §8）
RETRY_MAX = 2
RETRY_BACKOFF_BASE = 1.0
RETRY_BACKOFF_MAX = 8.0

# 加载/卸载失败不应中断主流程，仅记录告警
_ERROR_BODY_LIMIT = 500


@dataclass(slots=True)
class EmbedResult:
    """Embedding 响应（含可选的输入 token 统计）。"""

    embeddings: list[list[float]] = field(default_factory=list)
    prompt_tokens: int = 0
    usage_estimated: bool = False


def _message_dicts(messages: Sequence[Message | Mapping[str, Any]]) -> list[dict[str, str]]:
    """统一转换为 Ollama 需要的 {role, content} 列表。"""
    result: list[dict[str, str]] = []
    for item in messages:
        if isinstance(item, Message):
            result.append({"role": item.role, "content": item.content})
        else:
            result.append(
                {
                    "role": str(item.get("role", "user")),
                    "content": str(item.get("content", "")),
                }
            )
    return result


def _error_for_status(status: int, body: str) -> OllamaError:
    """把 HTTP 状态映射为可重试/不可重试异常。"""
    detail = body[:_ERROR_BODY_LIMIT].strip()
    message = f"Ollama HTTP {status}: {detail}"
    if status == 429 or status >= 500:
        return ServerError(message)
    return ClientError(message)


class OllamaClient:
    """Ollama HTTP 客户端。

    非流式请求内置重试（网络错误 / 5xx / 429，最多 2 次，指数退避）；
    流式请求不重试，避免重复产出增量。
    """

    def __init__(
        self,
        base_url: str | None = None,
        *,
        client: httpx.AsyncClient | None = None,
        timeout_s: float = 60.0,
    ) -> None:
        cfg = get_config()
        self.base_url = (base_url or cfg.ollama_base_url).rstrip("/")
        self.timeout_s = timeout_s
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(base_url=self.base_url, timeout=timeout_s)

    async def aclose(self) -> None:
        """关闭自建 httpx 客户端（注入的客户端由调用方管理）。"""
        if self._owns_client:
            await self._client.aclose()

    # ---- HTTP 基础 ----

    async def _request_json(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        timeout_s: float,
    ) -> dict[str, Any]:
        """带重试的 JSON 请求。"""
        last_error: OllamaError | None = None
        for attempt in range(RETRY_MAX + 1):
            try:
                async with asyncio.timeout(timeout_s):
                    response = await self._client.request(
                        method, path, json=json_body, timeout=timeout_s
                    )
                if response.status_code >= 400:
                    raise _error_for_status(response.status_code, response.text)
                try:
                    data = response.json()
                except ValueError as exc:
                    raise ServerError(f"Ollama 返回非法 JSON: {exc}") from exc
                if isinstance(data, dict) and data.get("error"):
                    raise ServerError(f"Ollama 返回错误: {data['error']}")
                return data if isinstance(data, dict) else {"data": data}
            except ClientError:
                raise
            except (ServerError, NetworkError) as exc:
                last_error = exc
            except (TimeoutError, httpx.HTTPError) as exc:
                last_error = NetworkError(f"Ollama 请求失败: {exc}")
            if attempt < RETRY_MAX:
                delay = min(RETRY_BACKOFF_BASE * (2**attempt), RETRY_BACKOFF_MAX)
                logger.warning(
                    "ollama_retry",
                    extra={
                        "event": "ollama_retry",
                        "error_type": type(last_error).__name__ if last_error else None,
                    },
                )
                await asyncio.sleep(delay)
        raise last_error or NetworkError("Ollama 请求失败")

    # ---- /api/chat ----

    async def chat(
        self,
        model: str,
        messages: Sequence[Message | Mapping[str, Any]],
        *,
        options: Mapping[str, Any] | None = None,
        keep_alive: str | int | None = None,
        json_format: bool = False,
        extra_body: Mapping[str, Any] | None = None,
        timeout_s: float = 60.0,
    ) -> ModelOutput:
        """非流式对话。`json_format=True` 时设置 format=json。"""
        payload: dict[str, Any] = {
            "model": model,
            "messages": _message_dicts(messages),
            "stream": False,
        }
        if keep_alive is not None:
            payload["keep_alive"] = keep_alive
        if json_format:
            payload["format"] = "json"
        if options:
            payload["options"] = dict(options)
        if extra_body:
            for k, v in extra_body.items():
                payload[k] = v

        data = await self._request_json("POST", "/api/chat", json_body=payload, timeout_s=timeout_s)
        message = data.get("message") or {}
        has_usage = "prompt_eval_count" in data or "eval_count" in data
        return ModelOutput(
            text=str(message.get("content", "")),
            thinking=str(message.get("thinking", "")),
            prompt_tokens=int(data.get("prompt_eval_count") or 0),
            completion_tokens=int(data.get("eval_count") or 0),
            usage_estimated=not has_usage,
            model=str(data.get("model") or model),
        )

    async def chat_stream(
        self,
        model: str,
        messages: Sequence[Message | Mapping[str, Any]],
        *,
        options: Mapping[str, Any] | None = None,
        keep_alive: str | int | None = None,
        json_format: bool = False,
        extra_body: Mapping[str, Any] | None = None,
        timeout_s: float = 60.0,
    ) -> AsyncIterator[TokenDelta]:
        """流式对话。逐条产出增量，末条 done=True 携带 token 统计。"""
        payload: dict[str, Any] = {
            "model": model,
            "messages": _message_dicts(messages),
            "stream": True,
        }
        if keep_alive is not None:
            payload["keep_alive"] = keep_alive
        if json_format:
            payload["format"] = "json"
        if options:
            payload["options"] = dict(options)
        if extra_body:
            for k, v in extra_body.items():
                payload[k] = v

        try:
            async with self._client.stream(
                "POST", "/api/chat", json=payload, timeout=timeout_s
            ) as response:
                if response.status_code >= 400:
                    body = (await response.aread()).decode("utf-8", errors="replace")
                    raise _error_for_status(response.status_code, body)
                async for line in response.aiter_lines():
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        data = json.loads(line)
                    except ValueError as exc:
                        raise ServerError(f"Ollama 流式响应非法 JSON: {exc}") from exc
                    if data.get("error"):
                        raise ServerError(f"Ollama 返回错误: {data['error']}")
                    message = data.get("message") or {}
                    yield TokenDelta(
                        delta=str(message.get("content", "")),
                        thinking=str(message.get("thinking", "")),
                        done=bool(data.get("done", False)),
                        prompt_tokens=int(data.get("prompt_eval_count") or 0),
                        completion_tokens=int(data.get("eval_count") or 0),
                        usage_received=(
                            "prompt_eval_count" in data or "eval_count" in data
                        ),
                    )
        except (TimeoutError, httpx.TimeoutException) as exc:
            # 流式只使用 httpx 的空闲读超时，不限制生成总时长
            raise ModelTimeoutError(f"Ollama 流式请求超时: {exc}") from exc
        except httpx.HTTPError as exc:
            raise NetworkError(f"Ollama 流式请求失败: {exc}") from exc

    # ---- /api/embed ----

    async def embed(
        self,
        model: str,
        texts: list[str] | str,
        *,
        keep_alive: str | int | None = None,
        timeout_s: float = 60.0,
    ) -> EmbedResult:
        """向量化。texts 为单字符串时按单条处理。"""
        payload: dict[str, Any] = {
            "model": model,
            "input": texts if isinstance(texts, list) else [texts],
        }
        if keep_alive is not None:
            payload["keep_alive"] = keep_alive

        data = await self._request_json("POST", "/api/embed", json_body=payload, timeout_s=timeout_s)
        embeddings = data.get("embeddings") or []
        return EmbedResult(
            embeddings=[[float(v) for v in vector] for vector in embeddings],
            prompt_tokens=int(data.get("prompt_eval_count") or 0),
            usage_estimated="prompt_eval_count" not in data,
        )

    # ---- /api/tags /api/ps /api/show ----

    async def tags(self, *, timeout_s: float = 10.0) -> list[dict[str, Any]]:
        """列出本地已拉取模型。"""
        data = await self._request_json("GET", "/api/tags", timeout_s=timeout_s)
        models = data.get("models") or []
        return [item for item in models if isinstance(item, dict)]

    async def ps(self, *, timeout_s: float = 10.0) -> list[dict[str, Any]]:
        """列出当前内存中已加载的模型（包含 expires_at / size_vram 等）。"""
        data = await self._request_json("GET", "/api/ps", timeout_s=timeout_s)
        models = data.get("models") or []
        return [item for item in models if isinstance(item, dict)]

    async def show(self, model: str, *, timeout_s: float = 10.0) -> dict[str, Any]:
        """获取模型详细元数据（digest / modelfile / parameters / template）。"""
        payload = {"name": model}
        return await self._request_json("POST", "/api/show", json_body=payload, timeout_s=timeout_s)

    # ---- 显式加载 / 卸载 ----

    async def load(
        self,
        model: str,
        *,
        keep_alive: str | int,
        embedding: bool = False,
        timeout_s: float = 60.0,
    ) -> None:
        """触发 Ollama 加载模型。

        对话/推理模型使用 `/api/generate` 空 prompt 预热；
        Embedding 模型不支持 generate，改用 `/api/embed` 单条空串预热。
        """
        if embedding:
            payload: dict[str, Any] = {
                "model": model,
                "input": [""],
                "keep_alive": keep_alive,
            }
            await self._request_json("POST", "/api/embed", json_body=payload, timeout_s=timeout_s)
            return
        payload = {
            "model": model,
            "prompt": "",
            "stream": False,
            "keep_alive": keep_alive,
        }
        await self._request_json("POST", "/api/generate", json_body=payload, timeout_s=timeout_s)

    async def unload(self, model: str, *, embedding: bool = False, timeout_s: float = 60.0) -> None:
        """显式卸载模型（keep_alive=0），用于槽2 让位。"""
        if embedding:
            payload: dict[str, Any] = {"model": model, "input": [""], "keep_alive": 0}
            await self._request_json("POST", "/api/embed", json_body=payload, timeout_s=timeout_s)
            return
        payload = {
            "model": model,
            "prompt": "",
            "stream": False,
            "keep_alive": 0,
        }
        await self._request_json("POST", "/api/generate", json_body=payload, timeout_s=timeout_s)
