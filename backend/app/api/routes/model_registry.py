"""模型注册表路由（P6 §5 / §6）。"""

from __future__ import annotations

import time
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError

from app.api.deps import require_user
from app.api.errors import ApiError
from app.db import repo
from app.infra.model_types import Message
from app.infra.providers.base import ChatOptions
from app.runtime_settings import get_runtime_settings

router = APIRouter(prefix="/api/model-registry", tags=["model-registry"])

Role = Literal["fast", "general", "reasoning", "embedding", "decision", "cloud", "other"]


class RegisteredModelCreate(BaseModel):
    key: str = Field(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_.-]+$")
    provider_key: str = Field(min_length=1)
    model_id: str = Field(min_length=1, max_length=128)
    display_name: str = ""
    role: Role
    tags: list[str] = Field(default_factory=list)
    enabled: bool = True
    context: int | None = Field(default=None, ge=1)
    params_b: float | None = Field(default=None, ge=0)
    quant: str | None = None
    dim: int | None = Field(default=None, ge=1)
    capabilities: str | None = None
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    max_tokens: int | None = Field(default=None, ge=1)
    keep_alive: str | None = None
    slot_type: Literal["resident", "exclusive"] = "resident"
    provider_extra_json: str | None = Field(default=None, description="Provider 额外请求参数(JSON)，如千问 enable_thinking")
    input_cost_per_million: float = Field(default=0.0, ge=0)
    output_cost_per_million: float = Field(default=0.0, ge=0)
    notes: str | None = None


class RegisteredModelUpdate(BaseModel):
    provider_key: str | None = None
    model_id: str | None = None
    display_name: str | None = None
    role: Role | None = None
    tags: list[str] | None = None
    enabled: bool | None = None
    context: int | None = Field(default=None, ge=1)
    params_b: float | None = Field(default=None, ge=0)
    quant: str | None = None
    dim: int | None = Field(default=None, ge=1)
    capabilities: str | None = None
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    max_tokens: int | None = Field(default=None, ge=1)
    keep_alive: str | None = None
    slot_type: Literal["resident", "exclusive"] | None = None
    provider_extra_json: str | None = None
    input_cost_per_million: float | None = Field(default=None, ge=0)
    output_cost_per_million: float | None = Field(default=None, ge=0)
    notes: str | None = None
    clear_fields: list[str] = Field(
        default_factory=list,
        description="显式清空的可选字段名；未列出的 null 仍表示不修改",
    )


class CandidatesRequest(BaseModel):
    provider_key: str


def _validate_role_fields(role: str, dim: int | None) -> None:
    if role == "embedding" and not dim:
        raise ApiError("validation_error", message="role=embedding 必须填写 dim")
    if role != "embedding" and dim:
        raise ApiError("validation_error", message="chat 类角色不允许填写 dim")


def _referenced_keys() -> set[str]:
    runtime = get_runtime_settings()
    keys: set[str] = set()
    for payload in (runtime.payload, runtime.defaults()):
        model = payload.model
        for role in ("fast", "general", "reasoning", "embedding", "decision", "cloud", "chat"):
            binding = model.binding(role)
            keys.add(binding.primary)
            keys.update(binding.fallback)
    return {key for key in keys if key}


def _item(model, provider) -> dict:
    return {
        "key": model.key,
        "provider_key": provider.key if provider else "",
        "provider_name": provider.name if provider else "",
        "provider_type": provider.type if provider else "",
        "provider_health": provider.health if provider else "unknown",
        "model_id": model.model_id,
        "display_name": model.display_name,
        "role": model.role,
        "tags": repo.json_loads(model.tags_json, []),
        "enabled": bool(model.enabled),
        "context": model.context,
        "params_b": model.params_b,
        "quant": model.quant,
        "dim": model.dim,
        "capabilities": [item for item in (model.capabilities or "").split(",") if item],
        "temperature": model.temperature,
        "max_tokens": model.max_tokens,
        "keep_alive": model.keep_alive,
        "slot_type": getattr(model, "slot_type", "resident"),
        "provider_extra_json": getattr(model, "provider_extra_json", None),
        "input_cost_per_million": float(getattr(model, "input_cost_per_million", 0.0) or 0.0),
        "output_cost_per_million": float(getattr(model, "output_cost_per_million", 0.0) or 0.0),
        "notes": model.notes,
        "created_at": model.created_at,
        "updated_at": model.updated_at,
    }


async def _item_with_provider(model) -> dict:
    provider = await repo.get_model_provider_by_id(int(model.provider_id))
    return _item(model, provider)


@router.get("")
async def list_registered_models(
    role: str | None = None,
    _user: dict = Depends(require_user),
) -> dict:
    """列出注册模型，可按 role 过滤。"""
    rows = await repo.list_registered_models(role=role)
    items = [await _item_with_provider(row) for row in rows]
    return {"items": items, "total": len(items)}


@router.post("", status_code=201)
async def create_registered_model(
    body: RegisteredModelCreate,
    _user: dict = Depends(require_user),
) -> dict:
    """注册模型：人工指定角色分类（无自动猜测）。"""
    provider = await repo.get_model_provider(body.provider_key)
    if provider is None:
        raise ApiError("not_found", message="Provider 不存在")
    if await repo.get_registered_model(body.key) is not None:
        raise ApiError("conflict", message=f"registry key 已存在: {body.key}")
    _validate_role_fields(body.role, body.dim)
    # 互斥槽 → 要求 Provider 是 lifecycle 类型（ollama / llamacpp）
    lifecycle_types = {"ollama", "llamacpp"}
    if body.slot_type == "exclusive" and str(provider.type) not in lifecycle_types:
        raise ApiError(
            "invalid_slot_type",
            status_code=400,
            message=f"互斥槽仅支持 ollama/llamacpp Provider，当前 Provider type={provider.type}",
        )
    try:
        row = await repo.create_registered_model(
            key=body.key,
            provider_id=int(provider.id),
            model_id=body.model_id,
            display_name=body.display_name or body.model_id,
            role=body.role,
            tags=body.tags,
            enabled=body.enabled,
            context=body.context,
            params_b=body.params_b,
            quant=body.quant,
            dim=body.dim,
            capabilities=body.capabilities
            or ("embed" if body.role == "embedding" else "chat,stream"),
            temperature=body.temperature,
            max_tokens=body.max_tokens,
            keep_alive=body.keep_alive,
            slot_type=body.slot_type,
            provider_extra_json=body.provider_extra_json,
            input_cost_per_million=body.input_cost_per_million,
            output_cost_per_million=body.output_cost_per_million,
            notes=body.notes,
        )
    except IntegrityError as exc:
        raise ApiError("conflict", message="同一 Provider 下 model_id 已注册") from exc
    return _item(row, provider)


@router.patch("/{model_key}")
async def update_registered_model(
    model_key: str,
    body: RegisteredModelUpdate,
    _user: dict = Depends(require_user),
) -> dict:
    """更新注册模型元数据/角色/推理参数。"""
    row = await repo.get_registered_model(model_key)
    if row is None:
        raise ApiError("not_found", message="注册模型不存在")
    effective_role = body.role or row.role
    clear_fields = set(body.clear_fields)
    mutable_fields = {
        "context", "params_b", "quant", "dim", "temperature", "max_tokens",
        "keep_alive", "provider_extra_json", "notes",
    }
    unknown = clear_fields - mutable_fields
    if unknown:
        raise ApiError("validation_error", message=f"以下字段不允许清空: {', '.join(sorted(unknown))}")
    effective_dim = None if "dim" in clear_fields else (
        body.dim if body.dim is not None else row.dim
    )
    _validate_role_fields(effective_role, effective_dim)
    if effective_role != "embedding" and effective_dim is not None and "dim" not in clear_fields:
        raise ApiError(
            "validation_error",
            message="非 embedding 角色已有 dim；请在 clear_fields 中显式包含 dim 后再切换角色",
        )

    fields: dict = {}
    for name in (
        "model_id",
        "display_name",
        "role",
        "tags",
        "enabled",
        "context",
        "params_b",
        "quant",
        "dim",
        "capabilities",
        "temperature",
        "max_tokens",
        "keep_alive",
        "slot_type",
        "provider_extra_json",
        "input_cost_per_million",
        "output_cost_per_million",
        "notes",
    ):
        value = getattr(body, name)
        if value is not None:
            fields[name] = value
        elif name in clear_fields:
            fields[name] = None
    if body.provider_key:
        provider = await repo.get_model_provider(body.provider_key)
        if provider is None:
            raise ApiError("not_found", message="Provider 不存在")
        fields["provider_id"] = int(provider.id)
    try:
        updated = await repo.update_registered_model(model_key, **fields)
    except IntegrityError as exc:
        raise ApiError("conflict", message="同一 Provider 下 model_id 已注册") from exc
    return await _item_with_provider(updated or row)


@router.delete("/{model_key}")
async def delete_registered_model(
    model_key: str,
    request: Request,
    _user: dict = Depends(require_user),
) -> dict:
    """删除注册模型；被任一锚点引用时返回 409。"""
    row = await repo.get_registered_model(model_key)
    if row is None:
        raise ApiError("not_found", message="注册模型不存在")
    if model_key in _referenced_keys():
        raise ApiError(
            "model_in_use", message="该模型仍被角色锚点引用，请先调整锚点绑定"
        )
    await repo.delete_registered_model(model_key)
    request.app.state.model_gateway.warmup.invalidate()
    return {"ok": True}


@router.post("/import-candidates")
async def import_candidates(
    body: CandidatesRequest,
    request: Request,
    _user: dict = Depends(require_user),
) -> dict:
    """拉取 Provider 候选模型名（仅表单预填，不自动入库/分类）。"""
    provider = await repo.get_model_provider(body.provider_key)
    if provider is None:
        raise ApiError("not_found", message="Provider 不存在")
    adapter = await request.app.state.model_gateway.resolver.adapter_for(provider)
    try:
        models = await adapter.list_models(timeout_s=min(10.0, float(provider.timeout_s or 60.0)))
    except Exception as exc:  # noqa: BLE001 - 拉取失败不阻断手工输入
        raise ApiError(
            "internal_error",
            status_code=502,
            message=f"候选拉取失败，可手工填写 model_id: {type(exc).__name__}",
        ) from exc
    return {
        "items": [
            {"model_id": item.model_id, "display_name": item.display_name or item.model_id}
            for item in models
        ],
        "total": len(models),
    }


@router.post("/{model_key}/test")
async def test_registered_model(
    model_key: str,
    request: Request,
    _user: dict = Depends(require_user),
) -> dict:
    """注册测试：embedding 探测维度，chat 发一条 1 token 对话。"""
    resolver = request.app.state.model_gateway.resolver
    resolved = await resolver.resolve(model_key)
    if resolved is None:
        raise ApiError("model_not_registered", message=f"模型未注册或已禁用: {model_key}")
    model, adapter = resolved
    started = time.perf_counter()
    try:
        if model.is_embedding:
            result = await adapter.embed(model.model_id, [""], timeout_s=model.timeout_s)
            vector = result.embeddings[0] if result.embeddings else []
            dim = len(vector)
            latency_ms = int((time.perf_counter() - started) * 1000)
            if model.dim and dim != model.dim:
                return {
                    "ok": False,
                    "reason": "dim_mismatch",
                    "dim": dim,
                    "expected": model.dim,
                    "latency_ms": latency_ms,
                }
            if not model.dim:
                await repo.update_registered_model(model_key, dim=dim)
            await repo.update_registered_model(model_key, capabilities="embed")
            return {"ok": True, "dim": dim, "latency_ms": latency_ms}
        await adapter.chat(
            model.model_id,
            [Message(role="user", content="hi")],
            options=ChatOptions(max_tokens=1),
            timeout_s=model.timeout_s,
        )
        latency_ms = int((time.perf_counter() - started) * 1000)
        await repo.update_registered_model(model_key, capabilities="chat,stream")
        return {"ok": True, "latency_ms": latency_ms}
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "reason": "provider_error",
            "error": f"{type(exc).__name__}: {exc}",
            "latency_ms": int((time.perf_counter() - started) * 1000),
        }
