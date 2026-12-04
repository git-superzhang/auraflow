"""定时任务调度器（docs/03-模块/任务运行时.md §6）。

APScheduler AsyncIOScheduler 包装；到点调用方负责把任务转入 TaskQueue。
"""

from __future__ import annotations

import importlib
from datetime import timezone
from typing import Any, Callable

from apscheduler.schedulers.asyncio import AsyncIOScheduler


def _resolve(func: str | Callable) -> Callable:
    """支持可调用对象或 `module:attr` / `module.attr` 字符串。"""
    if callable(func):
        return func
    target = func.replace(":", ".")
    module_name, _, attr = target.rpartition(".")
    if not module_name:
        raise ValueError(f"无法解析调度函数: {func}")
    return getattr(importlib.import_module(module_name), attr)


class Scheduler:
    """AsyncIOScheduler 封装。"""

    def __init__(self, queue: Any = None) -> None:
        self.queue = queue
        self._aps = AsyncIOScheduler(timezone="Asia/Shanghai")

    async def start(self) -> None:
        if not self._aps.running:
            self._aps.start()

    async def shutdown(self) -> None:
        if self._aps.running:
            self._aps.shutdown(wait=False)

    def add_job(
        self,
        job_id: str,
        func: str | Callable,
        trigger: dict[str, Any],
        tier: str = "scheduled",
    ) -> str:
        """注册定时任务；trigger 例：{"type": "cron", "hour": 3, "minute": 0}。"""
        trigger_type = trigger.get("type", "date")
        kwargs = {key: value for key, value in trigger.items() if key != "type"}
        job = self._aps.add_job(
            _resolve(func),
            trigger=trigger_type,
            id=job_id,
            replace_existing=True,
            **kwargs,
        )
        return job.id

    def remove_job(self, job_id: str) -> None:
        if self._aps.get_job(job_id) is not None:
            self._aps.remove_job(job_id)

    def add_cron_job(
        self,
        job_id: str,
        func: str | Callable,
        cron: str,
        *,
        timezone: str = "Asia/Shanghai",
    ) -> str:
        """注册 5 段 cron（分 时 日 月 周）；APScheduler 仅负责触发。"""
        from apscheduler.triggers.cron import CronTrigger

        job = self._aps.add_job(
            _resolve(func),
            trigger=CronTrigger.from_crontab(cron, timezone=timezone),
            id=job_id,
            replace_existing=True,
        )
        return job.id

    def next_run_at(self, job_id: str) -> str | None:
        job = self._aps.get_job(job_id)
        if job is None or job.next_run_time is None:
            return None
        return job.next_run_time.astimezone(timezone.utc).isoformat()

    def has_job(self, job_id: str) -> bool:
        return self._aps.get_job(job_id) is not None
