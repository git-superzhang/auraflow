"""API 路由：Prompt 资产管理（P7 §7）。"""

from __future__ import annotations

import json
import uuid

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.api.deps import require_user
from app.db.base import utcnow_iso
from app.db.session import get_session_factory

router = APIRouter(
    prefix="/api/prompts",
    tags=["prompts"],
    dependencies=[Depends(require_user)],
)


class PromptCreate(BaseModel):
    key: str = Field(..., min_length=1, max_length=64)
    name: str = Field(..., min_length=1, max_length=128)
    template: str
    agent_id: str | None = None
    variables_json: str = "[]"
    tags: str = "[]"


class PromptRollback(BaseModel):
    version: int = Field(..., ge=1)


async def _insert_version(
    session,
    prompt_id: str,
    version: int,
    template: str,
    variables_json: str,
    tags: str,
    ts: str,
) -> None:
    """写入版本快照；同一版本已存在时忽略，避免重复快照报错。"""
    await session.execute(
        sa.text(
            "INSERT OR IGNORE INTO prompt_versions"
            " (id, prompt_id, version, template, variables_json, tags, created_at)"
            " VALUES (:id, :prompt_id, :version, :template, :variables_json, :tags, :ts)"
        ),
        {
            "id": uuid.uuid4().hex,
            "prompt_id": prompt_id,
            "version": version,
            "template": template,
            "variables_json": variables_json,
            "tags": tags,
            "ts": ts,
        },
    )


@router.get("")
async def list_prompts(agent_id: str | None = None) -> dict:
    async with get_session_factory()() as session:
        sql = "SELECT id, `key`, name, template, agent_id, variables_json, version, tags, updated_at FROM prompts"
        params: dict = {}
        if agent_id:
            sql += " WHERE agent_id = :agent_id"
            params["agent_id"] = agent_id
        sql += " ORDER BY updated_at DESC"
        rows = (await session.execute(sa.text(sql), params)).fetchall()
    return {
        "items": [
            {
                "id": r[0], "key": r[1], "name": r[2], "template": r[3],
                "agent_id": r[4], "variables_json": r[5], "version": r[6],
                "tags": r[7], "updated_at": r[8],
            }
            for r in rows
        ]
    }


@router.post("")
async def create_prompt(body: PromptCreate) -> dict:
    new_id = uuid.uuid4().hex
    ts = utcnow_iso()
    try:
        json.loads(body.variables_json)
        json.loads(body.tags)
    except Exception:
        raise HTTPException(status_code=400, detail="variables_json / tags 须为合法 JSON")

    async with get_session_factory()() as session:
        await session.execute(
            sa.text(
                "INSERT INTO prompts"
                " (id, `key`, name, template, agent_id, variables_json, version, tags, created_at, updated_at)"
                " VALUES (:id, :key, :name, :template, :agent_id, :variables_json, 1, :tags, :ts, :ts)"
            ),
            {
                "id": new_id, "key": body.key, "name": body.name,
                "template": body.template, "agent_id": body.agent_id,
                "variables_json": body.variables_json, "tags": body.tags, "ts": ts,
            },
        )
        await _insert_version(
            session, new_id, 1, body.template, body.variables_json, body.tags, ts
        )
        await session.commit()
    return {"id": new_id, "version": 1}


@router.get("/{prompt_id}")
async def get_prompt(prompt_id: str) -> dict:
    async with get_session_factory()() as session:
        row = (
            await session.execute(
                sa.text(
                    "SELECT id, `key`, name, template, agent_id, variables_json, version, tags, updated_at"
                    " FROM prompts WHERE id = :id"
                ),
                {"id": prompt_id},
            )
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Prompt 不存在")
    return {
        "id": row[0], "key": row[1], "name": row[2], "template": row[3],
        "agent_id": row[4], "variables_json": row[5], "version": row[6],
        "tags": row[7], "updated_at": row[8],
    }


@router.put("/{prompt_id}")
async def update_prompt(prompt_id: str, body: PromptCreate) -> dict:
    ts = utcnow_iso()
    async with get_session_factory()() as session:
        row = (
            await session.execute(
                sa.text(
                    "SELECT version, template, variables_json, tags FROM prompts WHERE id = :id"
                ),
                {"id": prompt_id},
            )
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Prompt 不存在")
        old_version = int(row[0])
        # 先快照旧版本，再写入新版本；当前 prompts 行始终保存最新版
        await _insert_version(
            session, prompt_id, old_version, row[1], row[2], row[3], ts
        )
        await session.execute(
            sa.text(
                "UPDATE prompts SET `key` = :key, name = :name, template = :template,"
                " agent_id = :agent_id, variables_json = :variables_json, version = :version,"
                " tags = :tags, updated_at = :ts WHERE id = :id"
            ),
            {
                "id": prompt_id, "key": body.key, "name": body.name,
                "template": body.template, "agent_id": body.agent_id,
                "variables_json": body.variables_json, "version": old_version + 1,
                "tags": body.tags, "ts": ts,
            },
        )
        await _insert_version(
            session,
            prompt_id,
            old_version + 1,
            body.template,
            body.variables_json,
            body.tags,
            ts,
        )
        await session.commit()
    return {"id": prompt_id, "version": old_version + 1}


@router.get("/{prompt_id}/versions")
async def list_prompt_versions(prompt_id: str) -> dict:
    """版本历史（含当前版本），按版本号倒序。"""
    async with get_session_factory()() as session:
        exists = (
            await session.execute(
                sa.text("SELECT 1 FROM prompts WHERE id = :id"), {"id": prompt_id}
            )
        ).first()
        if exists is None:
            raise HTTPException(status_code=404, detail="Prompt 不存在")
        rows = (
            await session.execute(
                sa.text(
                    "SELECT version, template, variables_json, tags, created_at"
                    " FROM prompt_versions WHERE prompt_id = :id ORDER BY version DESC"
                ),
                {"id": prompt_id},
            )
        ).fetchall()
    return {
        "items": [
            {
                "version": r[0],
                "template": r[1],
                "variables_json": r[2],
                "tags": r[3],
                "created_at": r[4],
            }
            for r in rows
        ]
    }


@router.get("/{prompt_id}/versions/{version}")
async def get_prompt_version(prompt_id: str, version: int) -> dict:
    async with get_session_factory()() as session:
        row = (
            await session.execute(
                sa.text(
                    "SELECT version, template, variables_json, tags, created_at"
                    " FROM prompt_versions WHERE prompt_id = :id AND version = :version"
                ),
                {"id": prompt_id, "version": version},
            )
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="版本不存在")
    return {
        "version": row[0],
        "template": row[1],
        "variables_json": row[2],
        "tags": row[3],
        "created_at": row[4],
    }


@router.post("/{prompt_id}/rollback")
async def rollback_prompt(prompt_id: str, body: PromptRollback) -> dict:
    """回滚到指定历史版本：快照当前版本后写入目标版本，版本号继续递增。"""
    ts = utcnow_iso()
    async with get_session_factory()() as session:
        current = (
            await session.execute(
                sa.text(
                    "SELECT version, template, variables_json, tags FROM prompts WHERE id = :id"
                ),
                {"id": prompt_id},
            )
        ).fetchone()
        if current is None:
            raise HTTPException(status_code=404, detail="Prompt 不存在")
        target = (
            await session.execute(
                sa.text(
                    "SELECT template, variables_json, tags FROM prompt_versions"
                    " WHERE prompt_id = :id AND version = :version"
                ),
                {"id": prompt_id, "version": body.version},
            )
        ).fetchone()
        if target is None:
            raise HTTPException(status_code=404, detail="目标版本不存在")

        old_version = int(current[0])
        new_version = old_version + 1
        await _insert_version(
            session, prompt_id, old_version, current[1], current[2], current[3], ts
        )
        await session.execute(
            sa.text(
                "UPDATE prompts SET template = :template, variables_json = :variables_json,"
                " tags = :tags, version = :version, updated_at = :ts WHERE id = :id"
            ),
            {
                "id": prompt_id,
                "template": target[0],
                "variables_json": target[1],
                "tags": target[2],
                "version": new_version,
                "ts": ts,
            },
        )
        await _insert_version(
            session, prompt_id, new_version, target[0], target[1], target[2], ts
        )
        await session.commit()
    return {"id": prompt_id, "version": new_version, "rolled_back_to": body.version}


@router.delete("/{prompt_id}")
async def delete_prompt(prompt_id: str) -> dict:
    async with get_session_factory()() as session:
        await session.execute(
            sa.text("DELETE FROM prompt_versions WHERE prompt_id = :id"),
            {"id": prompt_id},
        )
        await session.execute(
            sa.text("DELETE FROM prompts WHERE id = :id"), {"id": prompt_id}
        )
        await session.commit()
    return {"ok": True}
