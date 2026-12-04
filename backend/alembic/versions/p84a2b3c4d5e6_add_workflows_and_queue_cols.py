"""P8 编排与任务队列：workflows / workflow_steps 建表，tasks/runs 增列。

Revision ID: p84a2b3c4d5e6
Revises: p83a2b3c4d5e6
Create Date: 2026-12-03

- workflows / workflow_steps：轻量顺序编排（docs/08-规划/P8 §7.2）
- tasks 增 workflow_id / step_seq：编排步骤任务关联
- runs 增 output_json：成功后持久化 Agent 输出，供编排数据映射取数
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "p84a2b3c4d5e6"
down_revision: str | None = "p83a2b3c4d5e6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    try:
        op.create_table(
            "workflows",
            sa.Column("id", sa.String(32), primary_key=True),
            sa.Column("key", sa.String(64), nullable=False, unique=True),
            sa.Column("name", sa.String(128), nullable=False),
            sa.Column("description", sa.Text, nullable=False, server_default=""),
            sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.true()),
            sa.Column("on_failure", sa.String(16), nullable=False, server_default="stop"),
            sa.Column("timeout_s", sa.Integer, nullable=False, server_default="1800"),
            sa.Column("created_at", sa.String(32), nullable=False),
            sa.Column("updated_at", sa.String(32), nullable=False),
        )
    except Exception:
        pass  # 表已存在时幂等跳过

    try:
        op.create_table(
            "workflow_steps",
            sa.Column("id", sa.String(32), primary_key=True),
            sa.Column(
                "workflow_id",
                sa.String(32),
                sa.ForeignKey("workflows.id"),
                nullable=False,
            ),
            sa.Column("seq", sa.Integer, nullable=False),
            sa.Column("agent_id", sa.String(64), nullable=False),
            sa.Column("config_id", sa.String(32), nullable=True),
            sa.Column("condition_json", sa.Text, nullable=True),
            sa.Column("input_map_json", sa.Text, nullable=False, server_default="{}"),
            sa.Column("created_at", sa.String(32), nullable=False),
            sa.UniqueConstraint("workflow_id", "seq", name="uq_workflow_steps_seq"),
        )
        op.create_index("idx_workflow_steps_wf", "workflow_steps", ["workflow_id"])
    except Exception:
        pass

    for table, column, col_type in (
        ("tasks", "workflow_id", sa.String(32)),
        ("tasks", "step_seq", sa.Integer),
        ("runs", "output_json", sa.Text),
    ):
        try:
            op.add_column(table, sa.Column(column, col_type, nullable=True))
        except Exception:
            pass


def downgrade() -> None:
    for table, column in (
        ("runs", "output_json"),
        ("tasks", "step_seq"),
        ("tasks", "workflow_id"),
    ):
        try:
            op.drop_column(table, column)
        except Exception:
            pass
    try:
        op.drop_index("idx_workflow_steps_wf", table_name="workflow_steps")
        op.drop_table("workflow_steps")
        op.drop_table("workflows")
    except Exception:
        pass
