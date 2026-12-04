"""管理员 API Key 与用量接口。"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from app.api.deps import require_user
from app.api.errors import ApiError
from app.db import repo
from app.db.base import utcnow_iso
from app.services.api_keys import VALID_SCOPES, generate_secret, serialize_key

router = APIRouter(
    prefix="/api/api-keys",
    tags=["api_keys"],
    dependencies=[Depends(require_user)],
)


class ApiKeyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    subject: str = ""
    tenant_id: str = "default"
    scopes: list[str] = Field(default_factory=list)
    allowed_models: list[str] = Field(default_factory=list)
    allowed_agents: list[str] = Field(default_factory=list)
    allowed_workflows: list[str] = Field(default_factory=list)
    allowed_tasks: list[str] = Field(default_factory=list)
    allowed_tenants: list[str] = Field(default_factory=list)
    expires_at: str | None = None
    rpm_limit: int = Field(default=0, ge=0)
    tpm_limit: int = Field(default=0, ge=0)
    concurrent_limit: int = Field(default=0, ge=0)
    token_budget: int = Field(default=0, ge=0)
    budget_amount: float = Field(default=0.0, ge=0)
    budget_period: Literal["day", "month", "total"] = "month"
    budget_policy: Literal["reject", "local_only", "allow_overage"] = "reject"


class ApiKeyUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    subject: str | None = None
    scopes: list[str] | None = None
    allowed_models: list[str] | None = None
    allowed_agents: list[str] | None = None
    allowed_workflows: list[str] | None = None
    allowed_tasks: list[str] | None = None
    allowed_tenants: list[str] | None = None
    enabled: bool | None = None
    expires_at: str | None = None
    rpm_limit: int | None = Field(default=None, ge=0)
    tpm_limit: int | None = Field(default=None, ge=0)
    concurrent_limit: int | None = Field(default=None, ge=0)
    token_budget: int | None = Field(default=None, ge=0)
    budget_amount: float | None = Field(default=None, ge=0)
    budget_period: Literal["day", "month", "total"] | None = None
    budget_policy: Literal["reject", "local_only", "allow_overage"] | None = None


def _validate_scopes(scopes: list[str]) -> None:
    invalid = set(scopes) - VALID_SCOPES
    if invalid:
        raise ApiError("validation_error", message=f"未知 scope: {', '.join(sorted(invalid))}")


def _values(body: ApiKeyCreate) -> dict:
    _validate_scopes(body.scopes)
    return {
        "name": body.name,
        "subject": body.subject,
        "tenant_id": body.tenant_id,
        "scopes_json": repo.json_dumps(sorted(set(body.scopes))),
        "allowed_models_json": repo.json_dumps(body.allowed_models),
        "allowed_agents_json": repo.json_dumps(body.allowed_agents),
        "allowed_workflows_json": repo.json_dumps(body.allowed_workflows),
        "allowed_tasks_json": repo.json_dumps(body.allowed_tasks),
        "allowed_tenants_json": repo.json_dumps(body.allowed_tenants),
        "expires_at": body.expires_at,
        "rpm_limit": body.rpm_limit,
        "tpm_limit": body.tpm_limit,
        "concurrent_limit": body.concurrent_limit,
        "token_budget": body.token_budget,
        "budget_amount": body.budget_amount,
        "budget_period": body.budget_period,
        "budget_policy": body.budget_policy,
        "budget_period_start": utcnow_iso(),
    }


@router.get("")
async def list_keys() -> dict:
    rows = await repo.list_api_keys()
    return {"items": [serialize_key(row) for row in rows], "total": len(rows), "scopes": sorted(VALID_SCOPES)}


@router.post("", status_code=201)
async def create_key(body: ApiKeyCreate) -> dict:
    secret_value, prefix, digest = generate_secret()
    values = _values(body)
    values.update({"key_prefix": prefix, "key_hash": digest})
    row = await repo.create_api_key(values)
    result = serialize_key(row)
    # 明文只在创建响应出现一次；管理列表和日志均不返回。
    result["api_key"] = secret_value
    return result


@router.patch("/{key_id}")
async def update_key(key_id: str, body: ApiKeyUpdate) -> dict:
    row = await repo.get_api_key(key_id)
    if row is None:
        raise ApiError("not_found", message="API Key 不存在")
    fields = body.model_dump(exclude_unset=True)
    if "scopes" in fields:
        _validate_scopes(fields["scopes"])
        fields["scopes_json"] = repo.json_dumps(fields.pop("scopes"))
    for name in ("allowed_models", "allowed_agents", "allowed_workflows", "allowed_tasks", "allowed_tenants"):
        if name in fields:
            fields[f"{name}_json"] = repo.json_dumps(fields.pop(name))
    updated = await repo.update_api_key(key_id, **fields)
    return serialize_key(updated or row)


@router.post("/{key_id}/revoke")
async def revoke_key(key_id: str) -> dict:
    row = await repo.get_api_key(key_id)
    if row is None:
        raise ApiError("not_found", message="API Key 不存在")
    updated = await repo.update_api_key(
        key_id, enabled=False, revoked_at=row.revoked_at or utcnow_iso()
    )
    return serialize_key(updated or row)


@router.get("/{key_id}/usage")
async def key_usage(
    key_id: str,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> dict:
    row = await repo.get_api_key(key_id)
    if row is None:
        raise ApiError("not_found", message="API Key 不存在")
    items, total = await repo.list_api_usage(key_id, limit=limit, offset=offset)
    return {
        "items": [
            {
                "id": item.id,
                "request_id": item.request_id,
                "operation": item.operation,
                "status_code": item.status_code,
                "tokens": item.tokens,
                "amount": item.amount,
                "estimated": item.estimated,
                "run_id": item.run_id,
                "task_id": item.task_id,
                "registry_key": item.registry_key,
                "error_code": item.error_code,
                "elapsed_ms": item.elapsed_ms,
                "ts": item.ts,
            }
            for item in items
        ],
        "total": total,
        "spent_tokens": row.spent_tokens,
        "spent_amount": row.spent_amount,
    }
