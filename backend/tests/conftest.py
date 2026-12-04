"""M5 测试公共夹具：独立临时 SQLite 与建表。"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from pathlib import Path

import pytest

from app.config import get_config
from app.db import models
from app.db.base import Base
from app.db.session import dispose_engine, get_engine


async def _create_schema() -> None:
    async with get_engine().begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        # FTS5 虚拟表不在 ORM 元数据内，测试库手动创建；内容由 repo 显式写入
        await conn.exec_driver_sql(models.FTS5_CREATE_SQL)


@pytest.fixture
def temp_db(tmp_path: Path) -> Iterator[None]:
    """把 DATABASE_URL 指向临时文件并建表；结束后恢复。"""
    cfg = get_config()
    original = cfg.database_url
    cfg.database_url = f"sqlite:///{tmp_path / 'm5.db'}"
    asyncio.run(dispose_engine())
    asyncio.run(_create_schema())
    # 建表连接绑定在建表事件循环上，释放后由各测试在自身事件循环重建
    asyncio.run(dispose_engine())
    try:
        yield
    finally:
        asyncio.run(dispose_engine())
        cfg.database_url = original
