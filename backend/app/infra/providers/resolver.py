"""注册表解析器：锚点/registry key → 注册模型 → Provider 适配器。

真相源是 SQLite `model_providers` / `model_registry`；本模块不缓存注册数据，
只缓存 Provider 适配器（按连接参数签名失效），保证管理端改动下一个请求即生效。
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from app.db import repo
from app.infra.crypto import decrypt_secret
from app.infra.providers.base import ProviderAdapter, ResolvedModel
from app.infra.providers.llamacpp_adapter import LlamaCppAdapter
from app.infra.providers.ollama_adapter import OllamaAdapter
from app.infra.providers.openai_compat import OpenAICompatAdapter

logger = logging.getLogger(__name__)


def _split_tags(raw: str | None) -> list[str]:
    return [item.strip() for item in (raw or "").split(",") if item.strip()]


def _load_tags(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        value = json.loads(raw)
    except ValueError:
        return _split_tags(raw)
    return [str(item).strip() for item in value if str(item).strip()] if isinstance(value, list) else []


def _to_resolved(model: Any, provider: Any) -> ResolvedModel:
    return ResolvedModel(
        key=str(model.key),
        model_id=str(model.model_id),
        display_name=str(model.display_name or model.key),
        role=str(model.role),
        provider_key=str(provider.key),
        provider_type=str(provider.type),
        base_url=str(provider.base_url),
        timeout_s=float(provider.timeout_s or 60.0),
        context=int(model.context) if model.context else None,
        dim=int(model.dim) if model.dim else None,
        params_b=float(model.params_b) if model.params_b else None,
        quant=str(model.quant) if model.quant else None,
        capabilities=_split_tags(model.capabilities),
        tags=_load_tags(model.tags_json),
        temperature=float(model.temperature) if model.temperature is not None else None,
        max_tokens=int(model.max_tokens) if model.max_tokens else None,
        keep_alive=model.keep_alive or None,
        slot_type=str(getattr(model, "slot_type", "resident") or "resident"),
        provider_extra_json=getattr(model, "provider_extra_json", None) or None,
        input_cost_per_million=float(getattr(model, "input_cost_per_million", 0.0) or 0.0),
        output_cost_per_million=float(getattr(model, "output_cost_per_million", 0.0) or 0.0),
    )


class RegistryResolver:
    """按注册表装配 Provider 适配器。"""

    def __init__(self) -> None:
        self._adapters: dict[str, tuple[tuple[Any, ...], ProviderAdapter]] = {}
        self._lock = asyncio.Lock()
        self._db_warned = False

    # ---- 查询 ----

    async def resolve(self, key: str) -> tuple[ResolvedModel, ProviderAdapter] | None:
        """按 registry key 解析；未注册/禁用/Provider 禁用返回 None。"""
        try:
            row = await repo.get_registered_model(key)
        except Exception as exc:  # noqa: BLE001 - 未迁移时降级为未注册
            self._warn_db(exc)
            return None
        if row is None or not row.enabled:
            return None
        try:
            provider = await repo.get_model_provider_by_id(int(row.provider_id))
        except Exception as exc:  # noqa: BLE001
            self._warn_db(exc)
            return None
        if provider is None or not provider.enabled:
            return None
        adapter = await self.adapter_for(provider)
        return _to_resolved(row, provider), adapter

    async def adapter_for(self, provider: Any) -> ProviderAdapter:
        """获取/创建 Provider 适配器（按连接参数签名缓存）。"""
        api_key = decrypt_secret(provider.api_key)
        signature = (
            str(provider.type),
            str(provider.base_url),
            api_key,
            float(provider.timeout_s or 60.0),
        )
        async with self._lock:
            cached = self._adapters.get(str(provider.key))
            if cached is not None and cached[0] == signature:
                return cached[1]
            if cached is not None:
                try:
                    await cached[1].aclose()
                except Exception:  # noqa: BLE001
                    pass
            adapter: ProviderAdapter
            if str(provider.type) == "ollama":
                adapter = OllamaAdapter(str(provider.base_url), timeout_s=signature[3])
            elif str(provider.type) == "llamacpp":
                adapter = LlamaCppAdapter(
                    str(provider.base_url),
                    api_key=api_key,
                    timeout_s=signature[3],
                )
            else:
                adapter = OpenAICompatAdapter(
                    str(provider.base_url),
                    provider_type=str(provider.type),
                    api_key=api_key,
                    timeout_s=signature[3],
                )
            self._adapters[str(provider.key)] = (signature, adapter)
            return adapter

    async def list_providers(self) -> list[Any]:
        try:
            return await repo.list_model_providers()
        except Exception as exc:  # noqa: BLE001
            self._warn_db(exc)
            return []

    async def list_models(self, role: str | None = None) -> list[Any]:
        try:
            return await repo.list_registered_models(role=role)
        except Exception as exc:  # noqa: BLE001
            self._warn_db(exc)
            return []

    # ---- 缓存管理 ----

    def invalidate(self, provider_key: str | None = None) -> None:
        """注册数据变化后清理适配器缓存（不关闭连接，下次复用时自然替换）。"""
        if provider_key is None:
            self._adapters.clear()
        else:
            self._adapters.pop(provider_key, None)

    async def aclose(self) -> None:
        async with self._lock:
            adapters = [item[1] for item in self._adapters.values()]
            self._adapters.clear()
        for adapter in adapters:
            try:
                await adapter.aclose()
            except Exception:  # noqa: BLE001
                pass

    def _warn_db(self, exc: Exception) -> None:
        if self._db_warned:
            return
        self._db_warned = True
        logger.warning(
            "model_registry_unavailable",
            extra={"event": "model_registry_unavailable", "error_type": type(exc).__name__},
        )
