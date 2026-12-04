"""route_log 增加候选数与回写原因。

Revision ID: d4e5f6a7b8c9
Revises: c3d4e5f6a7b8
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "d4e5f6a7b8c9"
down_revision: str | None = "c3d4e5f6a7b8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "route_log",
        sa.Column("writeback_reason", sa.String(length=32), nullable=False, server_default=""),
    )
    op.add_column(
        "route_log",
        sa.Column("candidate_count", sa.Integer(), nullable=False, server_default="0"),
    )


def downgrade() -> None:
    op.drop_column("route_log", "candidate_count")
    op.drop_column("route_log", "writeback_reason")
