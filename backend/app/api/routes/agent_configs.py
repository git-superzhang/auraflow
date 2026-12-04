"""API 路由：Agent 配置实例管理（P8 重构，收敛 params_json + Schema 校验）。

业务参数统一用 params_json（由 AgentManifest.config_schema 校验）。
defaults_json / dataset_default 保留为兼容 fallback，新写入不再使用。
"""

from __future__ import annotations

import json
import uuid
from typing import Any

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Request

from app.api.deps import get_registry, require_user
from app.db.base import utcnow_iso
from app.db.session import get_session_factory

router = APIRouter(
    prefix="/api/agent-configs",
    tags=["agent_configs"],
    dependencies=[Depends(require_user)],
)


def _validate_against_schema(schema: dict, params: Any) -> list[str]:
    """简易 JSON Schema 校验器（本项目最小集合）。

    支持 type=object/string/integer/number/boolean/array、properties、required、
    enum、default、minimum/maximum/minItems、additionalProperties=false。
    返回错误消息列表（空列表=通过）。
    """
    errors: list[str] = []
    if not schema:
        return errors

    def _walk(node: Any, sch: dict, path: str) -> None:
        if "type" in sch:
            expected = sch["type"]
            if expected == "object" and not isinstance(node, dict):
                errors.append(f"{path or '$'}: 应为 object")
                return
            if expected == "string" and not isinstance(node, str):
                errors.append(f"{path or '$'}: 应为 string")
            if expected == "integer" and not isinstance(node, int):
                errors.append(f"{path or '$'}: 应为 integer")
            if expected == "number" and not isinstance(node, (int, float)):
                errors.append(f"{path or '$'}: 应为 number")
            if expected == "boolean" and not isinstance(node, bool):
                errors.append(f"{path or '$'}: 应为 boolean")
            if expected == "array" and not isinstance(node, list):
                errors.append(f"{path or '$'}: 应为 array")
                return

        if isinstance(node, dict):
            if "required" in sch:
                for req in sch["required"]:
                    if req not in node:
                        errors.append(f"{path}.{req}: 必填字段缺失")
            if "properties" in sch:
                for prop, prop_sch in sch["properties"].items():
                    if prop in node:
                        _walk(node[prop], prop_sch, f"{path}.{prop}")
            if sch.get("additionalProperties") is False:
                allowed = set(sch.get("properties", {}).keys())
                for k in node:
                    if k not in allowed:
                        errors.append(f"{path}.{k}: 不允许的额外字段")
        elif isinstance(node, list):
            item_sch = sch.get("items")
            if item_sch:
                for idx, item in enumerate(node):
                    _walk(item, item_sch, f"{path}[{idx}]")
            if "minItems" in sch and len(node) < sch["minItems"]:
                errors.append(f"{path}: 数组长度 < {sch['minItems']}")
        elif isinstance(node, (int, float)):
            if "minimum" in sch and node < sch["minimum"]:
                errors.append(f"{path}: 值 {node} < minimum {sch['minimum']}")
            if "maximum" in sch and node > sch["maximum"]:
                errors.append(f"{path}: 值 {node} > maximum {sch['maximum']}")

        if "enum" in sch and node not in sch["enum"]:
            errors.append(f"{path}: 值 {node!r} 不在允许集合 {sch['enum']} 中")

    _walk(params, schema, "$")
    return errors


@router.get("")
async def list_agent_configs(request: Request) -> dict:
    """列出所有 Agent 配置实例。"""
    async with get_session_factory()() as session:
        rows = (
            await session.execute(
                sa.text(
                    "SELECT id, `key`, name, agent_id, enabled, params_json,"
                    " model_overrides_json, schedule_json, tier, priority, timeout_s,"
                    " updated_at FROM agent_configs ORDER BY agent_id, name"
                )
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
                # 新旧字段并存：前端可优先 params
                "params_json": r[5],
                "model_overrides_json": r[6],
                "schedule_json": r[7],
                "tier": r[8],
                "priority": r[9],
                "timeout_s": r[10],
                "updated_at": r[11],
            }
            for r in rows
        ]
    }


@router.post("")
async def create_agent_config(
    request: Request, body: dict, registry=Depends(get_registry)
) -> dict:
    """新建 Agent 配置实例。

    body.params（dict）将校验通过 config_schema；
    body.defaults_json（兼容）若提供会被解析并合入 params_json。
    """
    required = {"key", "name", "agent_id"}
    missing = required - body.keys()
    if missing:
        raise HTTPException(status_code=400, detail=f"缺少字段: {missing}")

    # 1. 取 AgentManifest.config_schema
    try:
        spec = registry.get_spec(body["agent_id"])
    except Exception:
        raise HTTPException(status_code=404, detail=f"Agent {body['agent_id']} 未注册")
    schema = getattr(spec, "config_schema", {}) or {}

    # 2. 组装 params（body.params → body.defaults_json → config_defaults 合并）
    params: Any = {}
    if "defaults_json" in body and isinstance(body["defaults_json"], str):
        try:
            params = json.loads(body["defaults_json"])
        except Exception:
            raise HTTPException(status_code=400, detail="defaults_json 不是合法 JSON")
    if "params" in body and isinstance(body["params"], dict):
        params = {**params, **body["params"]}
    defaults = getattr(spec, "config_defaults", {}) or {}
    # defaults 只补缺省值，不覆盖用户
    merged = {**defaults, **params}

    # 3. Schema 校验
    errors = _validate_against_schema(schema, merged)
    if errors:
        raise HTTPException(status_code=400, detail={"schema_errors": errors})

    new_id = uuid.uuid4().hex
    ts = utcnow_iso()
    async with get_session_factory()() as session:
        await session.execute(
            sa.text(
                "INSERT INTO agent_configs"
                " (id, `key`, name, agent_id, provider, enabled, params_json,"
                " defaults_json, model_overrides_json, schedule_json, tier, priority, timeout_s,"
                " dataset_default, created_at, updated_at)"
                " VALUES (:id, :key, :name, :agent_id, 'builtin', :enabled,"
                " :params_json, '{}', :model_overrides_json, :schedule_json,"
                " :tier, :priority, :timeout_s, '{}', :ts, :ts)"
            ),
            {
                "id": new_id,
                "key": body["key"],
                "name": body["name"],
                "agent_id": body["agent_id"],
                "enabled": 1 if body.get("enabled", True) else 0,
                "params_json": json.dumps(merged, ensure_ascii=False),
                "model_overrides_json": json.dumps(body.get("model_overrides_json", {}), ensure_ascii=False)
                if isinstance(body.get("model_overrides_json"), dict)
                else body.get("model_overrides_json", "{}"),
                "schedule_json": json.dumps(body.get("schedule_json", {}), ensure_ascii=False)
                if isinstance(body.get("schedule_json"), dict)
                else body.get("schedule_json", "{}"),
                "tier": body.get("tier", "scheduled"),
                "priority": body.get("priority", 0),
                "timeout_s": body.get("timeout_s", 600),
                "ts": ts,
            },
        )
        await session.commit()

    return {"id": new_id, "key": body["key"], "params": merged}


@router.put("/{config_id}")
async def update_agent_config(
    config_id: str, body: dict, registry=Depends(get_registry)
) -> dict:
    """更新 params / model_overrides_json 等。params 走 Schema 校验。"""
    async with get_session_factory()() as session:
        row = (
            await session.execute(
                sa.text("SELECT agent_id FROM agent_configs WHERE id = :id"),
                {"id": config_id},
            )
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="配置实例不存在")
    agent_id = row[0]

    try:
        spec = registry.get_spec(agent_id)
    except Exception:
        spec = None
    schema = getattr(spec, "config_schema", {}) if spec else {}

    updates: list[str] = []
    values: dict[str, Any] = {"id": config_id}

    if "name" in body and str(body["name"]).strip():
        updates.append("name = :name")
        values["name"] = str(body["name"]).strip()
    if "params" in body and isinstance(body["params"], dict) and spec is not None:
        errors = _validate_against_schema(schema, body["params"])
        if errors:
            raise HTTPException(status_code=400, detail={"schema_errors": errors})
        updates.append("params_json = :params_json")
        values["params_json"] = json.dumps(body["params"], ensure_ascii=False)
    if "model_overrides_json" in body:
        v = body["model_overrides_json"]
        updates.append("model_overrides_json = :model_overrides_json")
        values["model_overrides_json"] = json.dumps(v, ensure_ascii=False) if isinstance(v, dict) else v
    if "schedule_json" in body:
        v = body["schedule_json"]
        updates.append("schedule_json = :schedule_json")
        values["schedule_json"] = json.dumps(v, ensure_ascii=False) if isinstance(v, dict) else v
    if "tier" in body:
        updates.append("tier = :tier")
        values["tier"] = body["tier"]
    if "priority" in body:
        updates.append("priority = :priority")
        values["priority"] = int(body["priority"])
    if "timeout_s" in body:
        updates.append("timeout_s = :timeout_s")
        values["timeout_s"] = int(body["timeout_s"])
    if "enabled" in body:
        updates.append("enabled = :enabled")
        values["enabled"] = 1 if body["enabled"] else 0

    if not updates:
        return {"ok": True}

    updates.append("updated_at = :updated_at")
    values["updated_at"] = utcnow_iso()

    async with get_session_factory()() as session:
        await session.execute(
            sa.text(f"UPDATE agent_configs SET {', '.join(updates)} WHERE id = :id"),
            values,
        )
        await session.commit()
    return {"ok": True}


@router.delete("/{config_id}")
async def delete_agent_config(config_id: str) -> dict:
    """删除配置实例（若存在非终态任务返回 409）。"""
    async with get_session_factory()() as session:
        in_use = (
            await session.execute(
                sa.text(
                    "SELECT COUNT(*) FROM tasks WHERE agent_config_id = :cid"
                    " AND status NOT IN ('completed', 'failed', 'cancelled')"
                ),
                {"cid": config_id},
            )
        ).scalar_one()
        if in_use:
            raise HTTPException(status_code=409, detail="存在非终态关联任务")
        await session.execute(
            sa.text("DELETE FROM agent_configs WHERE id = :id"), {"id": config_id}
        )
        await session.commit()
    return {"ok": True}

