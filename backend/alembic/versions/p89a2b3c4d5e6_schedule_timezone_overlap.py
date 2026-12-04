"""Schedule 周期调度补充时区与重叠策略。

Revision ID: p89a2b3c4d5e6
Revises: p88a2b3c4d5e6
Create Date: 2026-12-03

schedules 增加 timezone / overlap_policy，供调度中心显式配置。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "p89a2b3c4d5e6"
down_revision: str | None = "p88a2b3c4d5e6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    cols = {c["name"] for c in inspector.get_columns("schedules")}
    if "timezone" not in cols:
        op.add_column(
            "schedules",
            sa.Column(
                "timezone", sa.String(length=64), nullable=False,
                server_default="Asia/Shanghai",
            ),
        )
    if "overlap_policy" not in cols:
        op.add_column(
            "schedules",
            sa.Column(
                "overlap_policy", sa.String(length=16), nullable=False,
                server_default="skip",
            ),
        )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    cols = {c["name"] for c in inspector.get_columns("schedules")}
    if "overlap_policy" in cols:
        op.drop_column("schedules", "overlap_policy")
    if "timezone" in cols:
        op.drop_column("schedules", "timezone")
