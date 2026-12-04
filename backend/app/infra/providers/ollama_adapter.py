"""Ollama 适配器：把现有 `OllamaClient` 收编到 ProviderAdapter 协议。

只有 Ollama Provider 声明 `lifecycle=True`（支持运行时 load/unload 与 keep_alive）。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from typing import Any

from app.infra.model_types import Message, ModelOutput, TokenDelta
from app.infra.ollama_client import EmbedResult, OllamaClient
from app.infra.providers.base import (
    ChatOptions,
    ProviderCapabilities,
    ProviderModelRef,
    ProviderType,
)


class OllamaAdapter:
    """Ollama Provider 适配器。"""

    type: ProviderType = "ollama"
    caps = ProviderCapabilities(
        chat=True,
        stream=True,
        embeddings=True,
        lifecycle=True,
        json_schema=False,
        list_models=True,
    )

    def __init__(self, base_url: str, *, timeout_s: float = 60.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_s = timeout_s
        self._client = OllamaClient(self.base_url)

    async def ping(self, *, timeout_s: float = 5.0) -> bool:
        try:
            await self._client.tags(timeout_s=timeout_s)
            return True
        except Exception:  # noqa: BLE001 - 探活失败统一返回 False
            return False

    async def list_models(self, *, timeout_s: float = 10.0) -> list[ProviderModelRef]:
        items = await self._client.tags(timeout_s=timeout_s)
        result: list[ProviderModelRef] = []
        for item in items:
            name = str(item.get("name") or "")
            if not name:
                continue
            details = item.get("details") if isinstance(item.get("details"), dict) else {}
            result.append(
                ProviderModelRef(model_id=name, display_name=name, details=dict(details or {}))
            )
        return result

    async def list_loaded_models(self, *, timeout_s: float = 10.0) -> list[str]:
        """调 Ollama /api/ps 查当前内存里的模型（含 expires_at）。"""
        try:
            items = await self._client.ps(timeout_s=timeout_s)
        except Exception:  # noqa: BLE001 - 探活失败返回空
            return []
        result: list[str] = []
        for item in items:
            name = str(item.get("name") or "")
            if name:
                result.append(name)
        return result

    @staticmethod
    def _options(options: ChatOptions | None) -> dict[str, Any]:
        if options is None:
            return {}
        mapped: dict[str, Any] = {}
        if options.temperature is not None:
            mapped["temperature"] = options.temperature
        if options.max_tokens is not None:
            mapped["num_predict"] = options.max_tokens
        if options.num_ctx is not None:
            mapped["num_ctx"] = options.num_ctx
        if options.top_p is not None:
            mapped["top_p"] = options.top_p
        if options.top_k is not None:
            mapped["top_k"] = options.top_k
        if options.stop:
            mapped["stop"] = options.stop
        return mapped

    async def chat(
        self,
        model_id: str,
        messages: Sequence[Message | Mapping[str, Any]],
        *,
        options: ChatOptions | None = None,
        json_mode: bool = False,
        timeout_s: float = 60.0,
    ) -> ModelOutput:
        return await self._client.chat(
            model_id,
            messages,
            options=self._options(options),
            keep_alive=options.keep_alive if options else None,
            json_format=json_mode,
            extra_body=options.extra_body if options else None,
            timeout_s=timeout_s,
        )

    async def _stream_impl(
        self,
        model_id: str,
        messages: Sequence[Message | Mapping[str, Any]],
        *,
        options: ChatOptions | None,
        timeout_s: float,
    ) -> AsyncIterator[TokenDelta]:
        async for delta in self._client.chat_stream(
            model_id,
            messages,
            options=self._options(options),
            keep_alive=options.keep_alive if options else None,
            extra_body=options.extra_body if options else None,
            timeout_s=timeout_s,
        ):
            yield delta

    def stream(
        self,
        model_id: str,
        messages: Sequence[Message | Mapping[str, Any]],
        *,
        options: ChatOptions | None = None,
        timeout_s: float = 60.0,
    ) -> AsyncIterator[TokenDelta]:
        return self._stream_impl(model_id, messages, options=options, timeout_s=timeout_s)

    async def embed(
        self,
        model_id: str,
        texts: list[str] | str,
        *,
        timeout_s: float = 60.0,
    ) -> EmbedResult:
        return await self._client.embed(model_id, texts, timeout_s=timeout_s)

    async def systemone(
        self,
        model_id: str,
        *,
        state: str,
        questions: dict,
        keep_alive: str = "30m",
        timeout_s: float = 120.0,
    ) -> dict:
        """Ollama 特有 /v1/systemone 结构化决策端点（d1router 协议）。

        返回原始 JSON dict；404/405 由调用方识别后降级 chat。
        """
        import httpx

        url = f"{self.base_url}/v1/systemone"
        payload = {
            "model": model_id,
            "state": state,
            "questions": questions,
            "keep_alive": keep_alive,
        }
        async with httpx.AsyncClient(timeout=timeout_s) as client:
            resp = await client.post(url, json=payload)
            if resp.status_code in (404, 405):
                return {"_fallback": "chat_not_available"}
            resp.raise_for_status()
            return resp.json()

    async def load(
        self,
        model_id: str,
        *,
        keep_alive: str | int = "30m",
        embedding: bool = False,
        timeout_s: float = 60.0,
    ) -> None:
        await self._client.load(
            model_id, keep_alive=keep_alive, embedding=embedding, timeout_s=timeout_s
        )

    async def unload(
        self, model_id: str, *, embedding: bool = False, timeout_s: float = 60.0
    ) -> None:
        await self._client.unload(model_id, embedding=embedding, timeout_s=timeout_s)

    async def aclose(self) -> None:
        await self._client.aclose()
