"""Agent 路由（docs/04-接口/API.md §4，P8 扩展 config_schema）。"""

from __future__ import annotations

from fastapi import APIRouter, Depends
import sqlalchemy as sa

from app.api.deps import get_registry, require_user
from app.db.session import get_session_factory

router = APIRouter(prefix="/api/agents", tags=["agents"])


def _summary(spec) -> dict:
    return {
        "name": spec.name,
        "version": spec.version,
        "description": spec.description,
        "execution_mode": spec.execution_mode.value,
        "default_model_profile": spec.default_model_profile,
        "allow_cloud": spec.allow_cloud,
        "estimated_duration_ms": spec.estimated_duration_ms,
        "resource_level": spec.resource_level.value,
        "status": "registered",
        # P7 扩展
        "resource_class": spec.resource_class.value,
        "supports_batch": spec.supports_batch,
        "roles_used": spec.roles_used,
        "provider": spec.provider,
        "min_interval_s": spec.min_interval_s,
        # P8 扩展
        "category": getattr(spec, "category", "batch"),
    }


@router.get("")
async def list_agents(
    registry=Depends(get_registry),
    _user: dict = Depends(require_user),
) -> dict:
    """已注册 Agent 列表。"""
    specs = registry.list_specs()
    return {"items": [_summary(spec) for spec in specs], "total": len(specs)}


@router.get("/{agent_id}/configs")
async def list_agent_configs_of_agent(
    agent_id: str,
    registry=Depends(get_registry),
    _user: dict = Depends(require_user),
) -> dict:
    """该 Agent 的配置实例（P8 §9.1 子资源，供合并页「配置」Tab 使用）。"""
    from app.api.errors import ApiError
    from app.domain.agents._sdk.registry import UnknownAgentError

    try:
        registry.get_spec(agent_id)
    except UnknownAgentError as exc:
        raise ApiError("not_found", message="Agent 不存在") from exc

    async with get_session_factory()() as session:
        rows = (
            await session.execute(
                sa.text(
                    "SELECT id, `key`, name, agent_id, enabled, params_json,"
                    " model_overrides_json, schedule_json, tier, priority, timeout_s,"
                    " updated_at FROM agent_configs WHERE agent_id = :agent_id"
                    " ORDER BY name"
                ),
                {"agent_id": agent_id},
            )
        ).fetchall()
    return {
        "items": [
            {
                "id": r[0],
                "key": r[1],
                "name": r[2],
                "agent_id": r[3],
                "enabled": bool(r[4]),
                "params_json": r[5],
                "model_overrides_json": r[6],
                "schedule_json": r[7],
                "tier": r[8],
                "priority": r[9],
                "timeout_s": r[10],
                "updated_at": r[11],
            }
            for r in rows
        ],
        "total": len(rows),
    }


@router.get("/{agent_id}")
async def get_agent(
    agent_id: str,
    registry=Depends(get_registry),
    _user: dict = Depends(require_user),
) -> dict:
    """Agent 详情（含输入/输出 JSON Schema + P8 config_schema）。"""
    from app.api.errors import ApiError
    from app.domain.agents._sdk.registry import UnknownAgentError

    try:
        spec = registry.get_spec(agent_id)
    except UnknownAgentError as exc:
        raise ApiError("not_found", message="Agent 不存在") from exc

    body = _summary(spec)
    body["input_schema"] = spec.input_schema.model_json_schema()
    body["output_schema"] = spec.output_schema.model_json_schema()
    # P8：配置 Schema 与默认值（可能为空 dict 表示无业务参数）
    body["config_schema"] = getattr(spec, "config_schema", {}) or {}
    body["config_defaults"] = getattr(spec, "config_defaults", {}) or {}
    return body
