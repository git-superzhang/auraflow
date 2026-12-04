"""SQLAlchemy 声明基类与通用工具。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """所有 ORM 模型的声明基类。"""


def utcnow_iso() -> str:
    """UTC ISO8601 时间戳（秒精度，带 Z 后缀），与 docs/02-架构/存储设计.md §3 约定一致。"""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def utc_after(seconds: float) -> str:
    """未来 `seconds` 秒的 UTC ISO 时间戳。"""
    target = datetime.now(timezone.utc) + timedelta(seconds=seconds)
    return target.strftime("%Y-%m-%dT%H:%M:%SZ")
