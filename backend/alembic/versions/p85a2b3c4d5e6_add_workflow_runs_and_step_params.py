"""P1 编排增强：workflow_runs 表 + 步骤级参数/模型覆盖列。

Revision ID: p85a2b3c4d5e6
Revises: p84a2b3c4d5e6
Create Date: 2026-12-03

- workflow_runs：编排运行链状态落库（进程重启后可查历史）
- workflow_steps.params_json：步骤级业务参数覆盖
- workflow_steps.model_overrides_json：步骤级模型覆盖
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "p85a2b3c4d5e6"
down_revision: str | None = "p84a2b3c4d5e6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    try:
        op.create_table(
            "workflow_runs",
            sa.Column("id", sa.String(32), primary_key=True),
            sa.Column("workflow_id", sa.String(32), nullable=False),
            sa.Column("workflow_name", sa.String(128), nullable=False, server_default=""),
            sa.Column("status", sa.String(16), nullable=False, server_default="running"),
            sa.Column("input_json", sa.Text, nullable=False, server_default="{}"),
            sa.Column("steps_json", sa.Text, nullable=False, server_default="[]"),
            sa.Column("error", sa.Text, nullable=True),
            sa.Column("started_at", sa.String(32), nullable=False),
            sa.Column("finished_at", sa.String(32), nullable=True),
        )
        op.create_index("idx_workflow_runs_wf", "workflow_runs", ["workflow_id"])
    except Exception:
        pass  # 表已存在时幂等跳过

    for column, col_type, default in (
        ("params_json", sa.Text, "{}"),
        ("model_overrides_json", sa.Text, None),
    ):
        try:
            op.add_column(
                "workflow_steps",
                sa.Column(column, col_type, nullable=default is None, server_default=default),
            )
        except Exception:
            pass

    # P1：任务级模型覆盖（Worker 建 Run 时透传到 runs.model_overrides_json）
    try:
        op.add_column("tasks", sa.Column("model_overrides_json", sa.Text, nullable=True))
    except Exception:
        pass


def downgrade() -> None:
    for column in ("model_overrides_json", "params_json"):
        try:
            op.drop_column("workflow_steps", column)
        except Exception:
            pass
    try:
        op.drop_column("tasks", "model_overrides_json")
    except Exception:
        pass
    try:
        op.drop_index("idx_workflow_runs_wf", table_name="workflow_runs")
        op.drop_table("workflow_runs")
    except Exception:
        pass
