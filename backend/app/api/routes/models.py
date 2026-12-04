"""Models 路由（P6 §6）：注册表视图 + Provider 健康缓存 + 生命周期操作。

与旧实现的根本差异：不再向 Ollama `/api/tags` 扫描全部模型，只展示**已注册**模型；
未注册模型一律不参与调度。
"""

from __future__ import annotations

import asyncio
import logging
import time

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from app.api.deps import require_user
from app.api.errors import ApiError
from app.db import repo

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/models", tags=["models"])

_GROUP_ORDER = ("fast", "general", "reasoning", "embedding", "cloud", "decision", "other")
_GROUP_LABELS = {
    "fast": "快模型",
    "general": "通用模型",
    "reasoning": "推理模型",
    "embedding": "向量模型",
    "cloud": "云端模型",
    "decision": "决策模型",
    "other": "其他",
}

_HEALTH_TTL_S = 30.0
_HEALTH_TIMEOUT_S = 3.0
# provider_key -> (checked_at_monotonic, ok, error)
_health_cache: dict[str, tuple[float, bool, str | None]] = {}


def _resolver(request: Request):
    return request.app.state.model_gateway.resolver


async def _provider_health(resolver, provider) -> tuple[bool, str | None]:
    """并发探活 + 30s 缓存，避免每次列表都打满 Provider。"""
    now = time.monotonic()
    cached = _health_cache.get(provider.key)
    if cached is not None and now - cached[0] < _HEALTH_TTL_S:
        return cached[1], cached[2]
    adapter = await resolver.adapter_for(provider)
    error: str | None = None
    ok = False
    try:
        ok = await asyncio.wait_for(
            adapter.ping(timeout_s=_HEALTH_TIMEOUT_S), timeout=_HEALTH_TIMEOUT_S + 0.5
        )
    except Exception as exc:  # noqa: BLE001
        error = f"{type(exc).__name__}: {exc}"
    if not ok and error is None:
        error = "ping 失败"
    _health_cache[provider.key] = (now, ok, error)
    return ok, error


def _status(health: str) -> str:
    if health == "ok":
        return "ok"
    if health == "down":
        return "down"
    return "registered"


class LoadAction(BaseModel):
    keep_alive: str | int | None = Field(default=None, description="覆盖注册的 keep_alive")
    timeout_s: float = 120.0


class UnloadAction(BaseModel):
    timeout_s: float = 60.0


@router.get("")
async def list_models(request: Request, _user: dict = Depends(require_user)) -> dict:
    """按角色分组返回已注册模型 + 各 Provider 健康态 + 槽口/加载状态。

    加载状态 = 内部 warmup 缓存 OR Provider 端真实加载列表（实时查 /api/ps 等）。
    """
    resolver = _resolver(request)
    warmup = request.app.state.model_gateway.warmup
    models = await repo.list_registered_models()
    providers = await repo.list_model_providers()
    provider_map = {int(item.id): item for item in providers}

    health: dict[int, tuple[bool, str | None, str]] = {}
    enabled = [item for item in providers if item.enabled]
    if enabled:
        results = await asyncio.gather(
            *(_provider_health(resolver, item) for item in enabled), return_exceptions=True
        )
        for provider, result in zip(enabled, results):
            if isinstance(result, Exception):
                health[int(provider.id)] = (False, str(result), "down")
            else:
                ok, error = result
                health[int(provider.id)] = (ok, error, "ok" if ok else "down")

    # 并发查每个 enabled Provider 的真实已加载模型列表
    # provider_key → list[model_id]
    provider_loaded: dict[int, list[str]] = {}
    loaded_results = await asyncio.gather(
        *(_fetch_provider_loaded(resolver, item) for item in enabled),
        return_exceptions=True,
    )
    for provider, result in zip(enabled, loaded_results):
        if isinstance(result, Exception):
            provider_loaded[int(provider.id)] = []
        else:
            provider_loaded[int(provider.id)] = result or []

    groups: dict[str, list[dict]] = {group: [] for group in _GROUP_ORDER}
    for model in models:
        provider = provider_map.get(int(model.provider_id))
        ok, error, state = health.get(int(model.provider_id), (False, None, "unknown"))
        adapter = await resolver.adapter_for(provider) if provider else None
        lifecycle = bool(adapter and getattr(adapter.caps, "lifecycle", False))
        slot_type = getattr(model, "slot_type", "resident") or "resident"

        # 真实 loaded 判断：内部缓存 OR Provider 端真实加载
        cached = lifecycle and warmup.is_loaded(model.key, slot_type)
        provider_ids = provider_loaded.get(int(model.provider_id), [])
        # Ollama /api/ps 返回的 name 可能带 tag（如 qwen3:latest），
        # 而注册表 model_id 可能不带 tag（如 qwen3）。宽松匹配：model_id 是 provider_name 的前缀或反之。
        real_loaded = lifecycle and _match_loaded_model(model.model_id, provider_ids)
        loaded = cached or real_loaded

        group = model.role if model.role in groups else "other"
        item = {
            "name": model.model_id,
            "profile_key": model.key,
            "registered": True,
            "group": group,
            "group_label": _GROUP_LABELS[group],
            "params_b": model.params_b or 0.0,
            "quant": model.quant or "-",
            "context": model.context or 0,
            "dim": model.dim,
            "slot": slot_type,
            "slot_capacity": warmup.exclusive_capacity if slot_type == "exclusive" else None,
            "keep_alive": model.keep_alive,
            "allow_cloud": False,
            "tags": repo.json_loads(model.tags_json, []),
            "status": _status(state),
            "loaded": loaded,
            "can_load": lifecycle,
            "size": "-",
            "modified_at": None,
            "capabilities": [c for c in (model.capabilities or "").split(",") if c],
            "details": {
                "provider_key": provider.key if provider else "",
                "provider_name": provider.name if provider else "",
                "provider_type": provider.type if provider else "",
                "provider_health": state,
                "provider_error": error,
                "model_id": model.model_id,
                "enabled": bool(model.enabled),
            },
        }
        groups[group].append(item)

    order = [group for group in _GROUP_ORDER if groups[group]]
    for group in groups:
        groups[group].sort(key=lambda it: str(it["profile_key"]))
    first_error = next((err for ok, err, _state in health.values() if not ok and err), None)
    return {
        "groups": {group: groups[group] for group in order},
        "group_order": order,
        "group_labels": _GROUP_LABELS,
        "ollama_reachable": any(ok for ok, _err, _state in health.values()),
        "ollama_error": first_error,
    }


def _match_loaded_model(model_id: str, loaded_ids: list[str]) -> bool:
    """宽松匹配注册表 model_id 与 Provider 端已加载 model_id。

    Ollama /api/ps 返回的 name 带 tag（如 qwen3:latest），但注册表可能是 qwen3。
    双向比对：model_id 是 loaded 的前缀 / loaded 是 model_id 的前缀 / 完全相等。
    """
    mid = model_id.lower()
    for loaded in loaded_ids:
        lid = loaded.lower()
        if mid == lid:
            return True
        # 去 tag 比对
        mid_base = mid.split(":", 1)[0]
        lid_base = lid.split(":", 1)[0]
        if mid_base == lid_base:
            return True
        # 前缀/包含（兜底）
        if mid.startswith(lid_base) or lid_base.startswith(mid_base):
            return True
        if lid.startswith(mid_base) or mid_base.startswith(lid):
            return True
    return False


async def _fetch_provider_loaded(resolver, provider) -> list[str]:
    """并发查单个 Provider 的已加载 model_id 列表。"""
    adapter = await resolver.adapter_for(provider)
    loaded = getattr(adapter, "list_loaded_models", None)
    if loaded is None:
        return []
    try:
        return await asyncio.wait_for(loaded(timeout_s=5.0), timeout=6.0)
    except Exception:  # noqa: BLE001
        return []


async def _resolve_ident(request: Request, ident: str):
    resolver = _resolver(request)
    resolved = await resolver.resolve(ident)
    if resolved is not None:
        return resolved
    # 兼容旧前端：允许用 Provider 上的真实 model_id 查找
    rows = await repo.list_registered_models()
    for row in rows:
        if row.model_id == ident:
            return await resolver.resolve(row.key)
    raise ApiError("model_not_registered", message=f"模型未注册: {ident}")


@router.post("/{ident}/load")
async def load_model(
    ident: str,
    request: Request,
    body: LoadAction | None = None,
    _user: dict = Depends(require_user),
) -> dict:
    """显式加载：接 slot_arbiter 按 slot_type 分流（resident 常驻 / exclusive LRU）。"""
    model, adapter = await _resolve_ident(request, ident)
    if not getattr(adapter.caps, "lifecycle", False):
        return {
            "ok": False,
            "reason": "provider_no_lifecycle",
            "name": model.key,
            "loaded": False,
        }
    try:
        await request.app.state.model_gateway.warmup.ensure_loaded(model, adapter)
    except Exception as exc:  # noqa: BLE001
        raise ApiError("internal_error", status_code=502, message=f"模型加载失败: {exc}") from exc
    warmup = request.app.state.model_gateway.warmup
    return {
        "ok": True,
        "name": model.key,
        "loaded": warmup.is_loaded(model.key, model.slot_type),
        "slot_type": model.slot_type,
    }


@router.post("/{ident}/unload")
async def unload_model(
    ident: str,
    request: Request,
    body: UnloadAction | None = None,
    _user: dict = Depends(require_user),
) -> dict:
    """显式卸载：接 slot_arbiter 分流。

    注意：llama.cpp router 模式（--models-preset + --sleep-idle-seconds）
    无手动卸载 API，会返回 {"ok": false, "reason": "router_no_unload"} ——
    前端应提示用户"等待 router 自动回收"。
    """
    model, adapter = await _resolve_ident(request, ident)
    if not getattr(adapter.caps, "lifecycle", False):
        return {
            "ok": False,
            "reason": "provider_no_lifecycle",
            "name": model.key,
            "loaded": True,
        }
    try:
        await request.app.state.model_gateway.warmup.unload(model, adapter)
    except Exception as exc:  # noqa: BLE001
        msg = str(exc)
        if "router" in msg.lower() and "不支持手动卸载" in msg:
            return {
                "ok": False,
                "reason": "router_no_unload",
                "message": msg,
                "name": model.key,
            }
        raise ApiError("internal_error", status_code=502, message=f"模型卸载失败: {exc}") from exc
    return {"ok": True, "name": model.key, "loaded": False}
