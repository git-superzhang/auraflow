"""P10：Schedule 调度计划支持编排链。

Revision ID: p94a2b3c4d5e6
Revises: p93a2b3c4d5e6
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "p94a2b3c4d5e6"
down_revision = "p93a2b3c4d5e6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    existing = {col["name"] for col in inspector.get_columns("schedules")}

    with op.batch_alter_table("schedules", schema=None) as batch_op:
        # 放宽 agent_id 约束：workflow 计划不填 agent_id
        batch_op.alter_column(
            "agent_id",
            existing_type=sa.String(length=64),
            nullable=True,
        )
        if "workflow_id" not in existing:
            batch_op.add_column(sa.Column("workflow_id", sa.String(length=32), nullable=True))
        if "last_run_id" not in existing:
            batch_op.add_column(sa.Column("last_run_id", sa.String(length=32), nullable=True))
        if "last_run_type" not in existing:
            batch_op.add_column(sa.Column("last_run_type", sa.String(length=16), nullable=True))


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    existing = {col["name"] for col in inspector.get_columns("schedules")}

    with op.batch_alter_table("schedules", schema=None) as batch_op:
        for col_name in ("last_run_type", "last_run_id", "workflow_id"):
            if col_name in existing:
                batch_op.drop_column(col_name)
        # 回滚 agent_id：恢复 NOT NULL（需确保无 NULL 行）
        batch_op.alter_column(
            "agent_id",
            existing_type=sa.String(length=64),
            nullable=False,
        )
