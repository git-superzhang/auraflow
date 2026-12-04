"""API Key 创建、HMAC 校验、脱敏与持久化用量。"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from dataclasses import dataclass, field
from typing import Any

from app.api.errors import ApiError
from app.config import get_config
from app.db import repo
from app.db.base import utcnow_iso

VALID_SCOPES = {
    "models:read",
    "chat:write",
    "embeddings:write",
    "router:write",
    "agents:run",
    "workflows:run",
    "runs:read",
    "admin",
}


class ApiKeyConfigurationError(ApiError):
    def __init__(self) -> None:
        super().__init__(
            "api_key_pepper_missing",
            status_code=503,
            message="服务端未配置 AURAFLOW_API_KEY_PEPPER，不能使用 API Key",
        )


def pepper() -> str:
    value = get_config().api_key_pepper
    if not value or len(value) < 16:
        raise ApiKeyConfigurationError()
    return value


def hash_secret(secret: str) -> str:
    return hmac.new(pepper().encode("utf-8"), secret.encode("utf-8"), hashlib.sha256).hexdigest()


def generate_secret() -> tuple[str, str, str]:
    raw = secrets.token_urlsafe(32)
    secret_value = f"afk_{raw}"
    return secret_value, secret_value[:12], hash_secret(secret_value)


@dataclass
class ApiKeyPrincipal:
    id: str
    name: str
    subject: str
    tenant_id: str
    scopes: set[str] = field(default_factory=set)
    allowed_models: set[str] = field(default_factory=set)
    allowed_agents: set[str] = field(default_factory=set)
    allowed_workflows: set[str] = field(default_factory=set)
    allowed_tasks: set[str] = field(default_factory=set)
    allowed_tenants: set[str] = field(default_factory=set)
    rpm_limit: int = 0
    tpm_limit: int = 0
    concurrent_limit: int = 0
    token_budget: int = 0
    budget_amount: float = 0.0
    budget_period: str = "month"
    budget_policy: str = "reject"

    def can(self, scope: str) -> bool:
        return "admin" in self.scopes or scope in self.scopes

    def authorize(self, scope: str) -> None:
        if not self.can(scope):
            raise ApiError("api_key_scope_forbidden", status_code=403, message=f"缺少 scope: {scope}")

    def authorize_model(self, model: str) -> None:
        if self.allowed_models and model not in self.allowed_models and "admin" not in self.scopes:
            raise ApiError("api_key_model_forbidden", status_code=403, message="模型不在 Key 白名单内")

    def authorize_agent(self, agent_id: str) -> None:
        if self.allowed_agents and agent_id not in self.allowed_agents and "admin" not in self.scopes:
            raise ApiError("api_key_agent_forbidden", status_code=403, message="Agent 不在 Key 白名单内")

    def authorize_workflow(self, workflow_id: str) -> None:
        if self.allowed_workflows and workflow_id not in self.allowed_workflows and "admin" not in self.scopes:
            raise ApiError("api_key_workflow_forbidden", status_code=403, message="Workflow 不在 Key 白名单内")

    def authorize_task(self, task: str) -> None:
        if self.allowed_tasks and task not in self.allowed_tasks and "admin" not in self.scopes:
            raise ApiError("api_key_task_forbidden", status_code=403, message="路由 task 不在 Key 白名单内")

    def authorize_tenant(self, tenant: str | None) -> None:
        if tenant and self.allowed_tenants and tenant not in self.allowed_tenants and "admin" not in self.scopes:
            raise ApiError("api_key_tenant_forbidden", status_code=403, message="tenant 不在 Key 授权范围")

    def owns(self, api_key_id: str | None) -> bool:
        return self.id == api_key_id or "admin" in self.scopes


def principal_from_row(row: Any) -> ApiKeyPrincipal:
    return ApiKeyPrincipal(
        id=row.id,
        name=row.name,
        subject=row.subject,
        tenant_id=row.tenant_id,
        scopes=set(json.loads(row.scopes_json or "[]")),
        allowed_models=set(json.loads(row.allowed_models_json or "[]")),
        allowed_agents=set(json.loads(row.allowed_agents_json or "[]")),
        allowed_workflows=set(json.loads(row.allowed_workflows_json or "[]")),
        allowed_tasks=set(json.loads(row.allowed_tasks_json or "[]")),
        allowed_tenants=set(json.loads(row.allowed_tenants_json or "[]")),
        rpm_limit=row.rpm_limit,
        tpm_limit=row.tpm_limit,
        concurrent_limit=row.concurrent_limit,
        token_budget=row.token_budget,
        budget_amount=row.budget_amount,
        budget_period=row.budget_period,
        budget_policy=row.budget_policy,
    )


def serialize_key(row: Any) -> dict[str, Any]:
    return {
        "id": row.id,
        "name": row.name,
        "key_prefix": row.key_prefix,
        "subject": row.subject,
        "tenant_id": row.tenant_id,
        "scopes": json.loads(row.scopes_json or "[]"),
        "allowed_models": json.loads(row.allowed_models_json or "[]"),
        "allowed_agents": json.loads(row.allowed_agents_json or "[]"),
        "allowed_workflows": json.loads(row.allowed_workflows_json or "[]"),
        "allowed_tasks": json.loads(row.allowed_tasks_json or "[]"),
        "allowed_tenants": json.loads(row.allowed_tenants_json or "[]"),
        "enabled": bool(row.enabled),
        "expires_at": row.expires_at,
        "last_used_at": row.last_used_at,
        "rpm_limit": row.rpm_limit,
        "tpm_limit": row.tpm_limit,
        "concurrent_limit": row.concurrent_limit,
        "token_budget": row.token_budget,
        "budget_amount": row.budget_amount,
        "budget_period": row.budget_period,
        "budget_policy": row.budget_policy,
        "spent_tokens": row.spent_tokens,
        "spent_amount": row.spent_amount,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "revoked_at": row.revoked_at,
    }


async def authenticate(secret: str) -> ApiKeyPrincipal:
    if not secret.startswith("afk_"):
        raise ApiError("api_key_invalid", status_code=401, message="API Key 无效")
    digest = hash_secret(secret)
    row = await repo.get_api_key_by_hash(digest)
    now = utcnow_iso()
    if row is None or not row.enabled or row.revoked_at is not None:
        raise ApiError("api_key_invalid", status_code=401, message="API Key 无效或已吊销")
    if row.expires_at and row.expires_at <= now:
        raise ApiError("api_key_expired", status_code=401, message="API Key 已过期")
    await repo.touch_api_key(row.id, now)
    return principal_from_row(row)
