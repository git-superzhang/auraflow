"""数据库引擎与异步会话管理（SQLite + aiosqlite）。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.config import BACKEND_ROOT, get_config

_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


def _ensure_sqlite_dir(url: str) -> None:
    """确保 SQLite 文件所在目录存在。"""
    if not url.startswith("sqlite"):
        return
    path_part = url.split("///", 1)[-1]
    if not path_part or path_part == ":memory:":
        return
    path = Path(path_part)
    if not path.is_absolute():
        path = BACKEND_ROOT / path
    path.parent.mkdir(parents=True, exist_ok=True)


def _set_sqlite_pragma(dbapi_connection, _connection_record) -> None:
    """连接建立时启用外键与 WAL（docs/02-架构/存储设计.md §3）。"""
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.close()


def get_engine() -> AsyncEngine:
    """获取异步引擎（懒加载单例）。"""
    global _engine
    if _engine is None:
        url = get_config().async_database_url
        _ensure_sqlite_dir(url)
        _engine = create_async_engine(url, echo=False, future=True)
        event.listen(_engine.sync_engine, "connect", _set_sqlite_pragma)
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    """获取会话工厂（懒加载单例）。"""
    global _session_factory
    if _session_factory is None:
        _session_factory = async_sessionmaker(
            get_engine(), expire_on_commit=False, class_=AsyncSession
        )
    return _session_factory


async def get_session() -> AsyncIterator[AsyncSession]:
    """FastAPI 依赖：逐请求提供会话。"""
    factory = get_session_factory()
    async with factory() as session:
        yield session


async def check_database() -> bool:
    """数据库连通性探针。"""
    try:
        async with get_session_factory()() as session:
            await session.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


async def dispose_engine() -> None:
    """关闭引擎并重置单例（应用退出/测试用）。"""
    global _engine, _session_factory
    if _engine is not None:
        await _engine.dispose()
    _engine = None
    _session_factory = None
