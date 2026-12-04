"""Provider 管理路由（P6 §6）。"""

from __future__ import annotations

import time
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from app.api.deps import require_user
from app.api.errors import ApiError
from app.db import repo
from app.infra.crypto import decrypt_secret, encrypt_secret, mask_secret

router = APIRouter(prefix="/api/providers", tags=["providers"])

ProviderType = Literal["ollama", "llamacpp", "openai_compat"]


class ProviderCreate(BaseModel):
    key: str = Field(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")
    name: str = Field(min_length=1, max_length=128)
    type: ProviderType
    base_url: str = Field(min_length=1)
    api_key: str | None = None
    enabled: bool = True
    timeout_s: float = Field(default=60.0, ge=1.0, le=600.0)


class ProviderUpdate(BaseModel):
    name: str | None = None
    type: ProviderType | None = None
    base_url: str | None = None
    # 留空 = 不修改；非空 = 覆盖为新密钥
    api_key: str | None = None
    enabled: bool | None = None
    timeout_s: float | None = Field(default=None, ge=1.0, le=600.0)


def _resolver(request: Request):
    return request.app.state.model_gateway.resolver


def _item(provider, model_count: int) -> dict:
    return {
        "key": provider.key,
        "name": provider.name,
        "type": provider.type,
        "base_url": provider.base_url,
        "api_key": mask_secret(decrypt_secret(provider.api_key)),
        "enabled": bool(provider.enabled),
        "timeout_s": float(provider.timeout_s),
        "health": provider.health,
        "last_check_at": provider.last_check_at,
        "last_error": provider.last_error,
        "model_count": model_count,
    }


@router.get("")
async def list_providers(
    request: Request,
    _user: dict = Depends(require_user),
) -> dict:
    """列出全部 Provider（api_key 掩码，含健康缓存态）。"""
    rows = await repo.list_model_providers()
    items = []
    for row in rows:
        count = await repo.count_registered_models_for_provider(int(row.id))
        items.append(_item(row, count))
    return {"items": items, "total": len(items)}


@router.post("", status_code=201)
async def create_provider(
    body: ProviderCreate,
    request: Request,
    _user: dict = Depends(require_user),
) -> dict:
    """新增 Provider。"""
    if await repo.get_model_provider(body.key) is not None:
        raise ApiError("conflict", message=f"Provider key 已存在: {body.key}")
    row = await repo.create_model_provider(
        key=body.key,
        name=body.name,
        type=body.type,
        base_url=body.base_url.rstrip("/"),
        api_key=encrypt_secret(body.api_key),
        enabled=body.enabled,
        timeout_s=body.timeout_s,
    )
    _resolver(request).invalidate(body.key)
    return _item(row, 0)


@router.patch("/{provider_key}")
async def update_provider(
    provider_key: str,
    body: ProviderUpdate,
    request: Request,
    _user: dict = Depends(require_user),
) -> dict:
    """更新 Provider；api_key 留空表示不变。"""
    row = await repo.get_model_provider(provider_key)
    if row is None:
        raise ApiError("not_found", message="Provider 不存在")
    fields: dict = {}
    for name in ("name", "type", "base_url", "enabled", "timeout_s"):
        value = getattr(body, name)
        if value is not None:
            fields[name] = value.rstrip("/") if name == "base_url" else value
    if body.api_key:
        fields["api_key"] = encrypt_secret(body.api_key)
    updated = await repo.update_model_provider(provider_key, **fields)
    _resolver(request).invalidate(provider_key)
    count = await repo.count_registered_models_for_provider(int(row.id))
    return _item(updated or row, count)


@router.delete("/{provider_key}")
async def delete_provider(
    provider_key: str,
    request: Request,
    _user: dict = Depends(require_user),
) -> dict:
    """删除 Provider；下仍有注册模型时返回 409。"""
    row = await repo.get_model_provider(provider_key)
    if row is None:
        raise ApiError("not_found", message="Provider 不存在")
    count = await repo.count_registered_models_for_provider(int(row.id))
    if count > 0:
        raise ApiError(
            "provider_in_use",
            message=f"Provider 下仍有 {count} 个注册模型，请先删除或迁移",
        )
    await repo.delete_model_provider(provider_key)
    _resolver(request).invalidate(provider_key)
    return {"ok": True}


@router.post("/{provider_key}/test")
async def test_provider(
    provider_key: str,
    request: Request,
    _user: dict = Depends(require_user),
) -> dict:
    """连通性测试：ping + 延迟 + 候选数量，并刷新 health。"""
    row = await repo.get_model_provider(provider_key)
    if row is None:
        raise ApiError("not_found", message="Provider 不存在")
    resolver = _resolver(request)
    adapter = await resolver.adapter_for(row)
    started = time.perf_counter()
    ok = False
    error: str | None = None
    model_count: int | None = None
    try:
        ok = await adapter.ping(timeout_s=min(5.0, float(row.timeout_s or 60.0)))
        if ok:
            try:
                models = await adapter.list_models(timeout_s=min(10.0, float(row.timeout_s or 60.0)))
                model_count = len(models)
            except Exception:  # noqa: BLE001 - 候选拉取失败不影响探活结论
                model_count = None
        else:
            error = "ping 失败"
    except Exception as exc:  # noqa: BLE001
        error = f"{type(exc).__name__}: {exc}"
    latency_ms = int((time.perf_counter() - started) * 1000)
    await repo.update_model_provider_health(
        provider_key, health="ok" if ok else "down", last_error=error
    )
    return {
        "ok": ok,
        "latency_ms": latency_ms,
        "model_count": model_count,
        "error": error,
    }
