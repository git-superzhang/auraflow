"""P4 路由决策 fallback / 默认 chat 独立标记。

Revision ID: p93a2b3c4d5e6
Revises: p92a2b3c4d5e6
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "p93a2b3c4d5e6"
down_revision = "p92a2b3c4d5e6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    columns = {column["name"] for column in inspector.get_columns("route_log")}
    if "decision_fallback" not in columns:
        op.add_column(
            "route_log",
            sa.Column("decision_fallback", sa.Boolean(), nullable=False, server_default=sa.false()),
        )
    if "default_chat_fallback" not in columns:
        op.add_column(
            "route_log",
            sa.Column("default_chat_fallback", sa.Boolean(), nullable=False, server_default=sa.false()),
        )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    columns = {column["name"] for column in inspector.get_columns("route_log")}
    if "default_chat_fallback" in columns:
        op.drop_column("route_log", "default_chat_fallback")
    if "decision_fallback" in columns:
        op.drop_column("route_log", "decision_fallback")
