"""route_log 增加文本、概率分布与执行轨迹。

Revision ID: c3d4e5f6a7b8
Revises: b2c3d4e5f6a7
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "c3d4e5f6a7b8"
down_revision: str | None = "b2c3d4e5f6a7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("route_log", sa.Column("text", sa.Text(), nullable=False, server_default=""))
    op.add_column(
        "route_log", sa.Column("probabilities", sa.Text(), nullable=False, server_default="{}")
    )
    op.add_column("route_log", sa.Column("trace", sa.Text(), nullable=False, server_default="[]"))


def downgrade() -> None:
    op.drop_column("route_log", "trace")
    op.drop_column("route_log", "probabilities")
    op.drop_column("route_log", "text")
