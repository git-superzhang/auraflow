"""Checkpoint 存储（docs/03-模块/任务运行时.md §8）。"""

from __future__ import annotations

from typing import Any

from app.db import repo


class DbCheckpointStore:
    """SQLite 断点存储：每步 UPSERT 语义（实际按 created_at 取最新一条）。"""

    async def save(self, run_id: str, step_name: str, data: dict[str, Any]) -> str:
        return await repo.save_checkpoint(run_id, step_name, data)

    async def load(self, run_id: str) -> dict[str, Any] | None:
        return await repo.load_checkpoint(run_id)
