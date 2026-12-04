"""BatchStore：批处理条目台账（P7 §6.5）。

`batch_items` 表为断点真相源；续跑只取 pending。
"""

from __future__ import annotations

import time
import uuid
from typing import Any

from app.db.base import utcnow_iso
from app.db.session import get_session_factory


MAX_BATCH_ITEMS = 100_000


class BatchItemRef:
    """单条台账条目。"""

    __slots__ = ("item_key", "status", "output_json", "error", "retry_count")

    def __init__(
        self,
        item_key: str,
        status: str = "pending",
        output_json: str = "",
        error: str = "",
        retry_count: int = 0,
    ) -> None:
        self.item_key = item_key
        self.status = status  # pending / done / failed / skipped
        self.output_json = output_json
        self.error = error
        self.retry_count = retry_count


class BatchStore:
    """批处理台账存储。

    表结构（见 Alembic 迁移）：
        id TEXT PK, task_id TEXT, item_key TEXT,
        status TEXT, output_json TEXT, error TEXT, retry_count INT,
        created_at TEXT, updated_at TEXT
    """

    def __init__(self) -> None:
        self._initialized: set[str] = set()  # task_id -> 是否已初始化

    async def initialize_items(
        self, task_id: str, items: list[tuple[str, dict]]
    ) -> int:
        """首次运行：把全部条目写入 batch_items（分批 1000 条）。

        返回实际写入条数（跳过已存在的）。
        """
        if task_id in self._initialized:
            return 0
        if len(items) > MAX_BATCH_ITEMS:
            raise ValueError(f"批处理条目超限：{len(items)} > {MAX_BATCH_ITEMS}")

        import sqlalchemy as sa

        written = 0
        async with get_session_factory()() as session:
            for i in range(0, len(items), 1000):
                batch = items[i : i + 1000]
                params = [
                    {
                        "id": uuid.uuid4().hex,
                        "task_id": task_id,
                        "item_key": key,
                        "status": "pending",
                        "created_at": utcnow_iso(),
                        "updated_at": utcnow_iso(),
                    }
                    for key, _ in batch
                ]
                if params:
                    await session.execute(
                        sa.text(
                            "INSERT OR IGNORE INTO batch_items"
                            " (id, task_id, item_key, status, created_at, updated_at)"
                            " VALUES (:id, :task_id, :item_key, :status, :created_at, :updated_at)"
                        ),
                        params,
                    )
                    written += len(params)
            await session.commit()
        self._initialized.add(task_id)
        return written

    async def list_pending(self, task_id: str, limit: int = 1000) -> list[BatchItemRef]:
        """取 pending 条目（续跑只取这些）。"""
        import sqlalchemy as sa

        async with get_session_factory()() as session:
            rows = (
                await session.execute(
                    sa.text(
                        "SELECT item_key, status, output_json, error, retry_count"
                        " FROM batch_items WHERE task_id = :task_id AND status = 'pending'"
                        " ORDER BY rowid LIMIT :limit"
                    ),
                    {"task_id": task_id, "limit": limit},
                )
            ).fetchall()
        return [BatchItemRef(r[0], r[1], r[2], r[3], r[4]) for r in rows]

    async def mark_done(
        self, task_id: str, item_key: str, output_json: str
    ) -> None:
        await self._update_status(task_id, item_key, "done", output_json=output_json)

    async def mark_failed(
        self, task_id: str, item_key: str, error: str, retry_count: int = 0
    ) -> None:
        await self._update_status(
            task_id, item_key, "failed", error=error, retry_count=retry_count
        )

    async def mark_skipped(self, task_id: str, item_key: str) -> None:
        await self._update_status(task_id, item_key, "skipped")

    async def _update_status(
        self,
        task_id: str,
        item_key: str,
        status: str,
        *,
        output_json: str = "",
        error: str = "",
        retry_count: int = 0,
    ) -> None:
        import sqlalchemy as sa

        updates = ["status = :status", "updated_at = :updated_at"]
        params: dict[str, Any] = {
            "status": status,
            "updated_at": utcnow_iso(),
            "task_id": task_id,
            "item_key": item_key,
        }
        if output_json:
            updates.append("output_json = :output_json")
            params["output_json"] = output_json
        if error:
            updates.append("error = :error")
            params["error"] = error
        if retry_count:
            updates.append("retry_count = :retry_count")
            params["retry_count"] = retry_count

        sql = f"UPDATE batch_items SET {', '.join(updates)} WHERE task_id = :task_id AND item_key = :item_key"

        async with get_session_factory()() as session:
            await session.execute(sa.text(sql), params)
            await session.commit()

    async def summary(self, task_id: str) -> dict[str, int]:
        """返回 {pending, done, failed, skipped}。"""
        import sqlalchemy as sa

        async with get_session_factory()() as session:
            rows = (
                await session.execute(
                    sa.text(
                        "SELECT status, COUNT(*) FROM batch_items"
                        " WHERE task_id = :task_id GROUP BY status"
                    ),
                    {"task_id": task_id},
                )
            ).fetchall()
        summary = {"pending": 0, "done": 0, "failed": 0, "skipped": 0}
        for status, count in rows:
            summary[status] = count
        summary["total"] = sum(summary.values())
        return summary
