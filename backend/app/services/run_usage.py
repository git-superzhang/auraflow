"""公共 Run 的 token 用量只读聚合。

Task/Run 不持久化累计 token；从成功的模型调用日志按 Task 或 Workflow 子 Task
汇总。独立成服务避免 API 路由直接拼装跨表 SQL，也便于其他运行视图复用。
"""

from __future__ import annotations

from typing import Any, Iterable

from sqlalchemy import func, select

from app.db.models import ModelCallLog
from app.db.session import get_session_factory

ZERO_USAGE = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}


def _usage(prompt: int, completion: int) -> dict[str, int]:
    return {
        "prompt_tokens": int(prompt or 0),
        "completion_tokens": int(completion or 0),
        "total_tokens": int(prompt or 0) + int(completion or 0),
    }


async def task_usage(task_id: str, run_id: str | None = None) -> dict[str, int]:
    conditions = [ModelCallLog.task_id == task_id]
    if run_id:
        conditions.append(ModelCallLog.run_id == run_id)
    async with get_session_factory()() as session:
        row = await session.execute(
            select(
                func.coalesce(func.sum(ModelCallLog.prompt_tokens), 0),
                func.coalesce(func.sum(ModelCallLog.completion_tokens), 0),
            ).where(*conditions, ModelCallLog.status == "ok")
        )
        prompt, completion = row.one()
    return _usage(prompt, completion)


async def workflow_usage(task_ids: Iterable[str]) -> dict[str, int]:
    ids = list(dict.fromkeys(task_ids))
    if not ids:
        return dict(ZERO_USAGE)
    async with get_session_factory()() as session:
        row = await session.execute(
            select(
                func.coalesce(func.sum(ModelCallLog.prompt_tokens), 0),
                func.coalesce(func.sum(ModelCallLog.completion_tokens), 0),
            ).where(ModelCallLog.task_id.in_(ids), ModelCallLog.status == "ok")
        )
        prompt, completion = row.one()
    return _usage(prompt, completion)


async def workflow_step_output(steps: list[Any]) -> Any:
    """最后一个有输出的步骤作为 Workflow 对外输出；调用方负责 JSON 解析。"""
    from app.db.repo import json_loads

    for step in reversed(steps):
        if step.output_json:
            candidate = json_loads(step.output_json, None)
            if candidate is not None:
                return candidate
    return None
