"""route_log 增加人工纠错反馈与向量层异常标记。

Revision ID: f6a7b8c9d0e1
Revises: e5f6a7b8c9d0
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "f6a7b8c9d0e1"
down_revision: str | None = "e5f6a7b8c9d0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 人工反馈：correct / misrouted / NULL（未标记）
    op.add_column("route_log", sa.Column("feedback", sa.String(length=16), nullable=True))
    op.add_column("route_log", sa.Column("correct_label", sa.String(length=16), nullable=True))
    op.add_column("route_log", sa.Column("feedback_at", sa.String(length=32), nullable=True))
    # 向量层异常哨兵：异常类型名，正常为空串；用于监控静默降级
    op.add_column(
        "route_log",
        sa.Column("vector_error", sa.String(length=32), nullable=False, server_default=""),
    )


def downgrade() -> None:
    op.drop_column("route_log", "vector_error")
    op.drop_column("route_log", "feedback_at")
    op.drop_column("route_log", "correct_label")
    op.drop_column("route_log", "feedback")
