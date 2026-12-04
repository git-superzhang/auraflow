# 职责：workflow_steps 增加 step_type / code，支持编排内联 Python 步骤
# 依赖：alembic / sqlalchemy，基于 p86a2b3c4d5e6
# 关系：Orchestrator 按 step_type 分流（agent 调用 Agent，python 执行内联代码）
"""workflow_steps 增加 Python 步骤支持。

Revision ID: p87a2b3c4d5e6
Revises: p86a2b3c4d5e6
Create Date: 2026-12-03

- step_type：agent（默认）| python
- code：python 步骤内联代码；agent 步骤为 NULL
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "p87a2b3c4d5e6"
down_revision: str | None = "p86a2b3c4d5e6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 为什么：历史库可能已手工加过列，按实际表结构幂等补齐
    inspector = sa.inspect(op.get_bind())
    cols = {c["name"] for c in inspector.get_columns("workflow_steps")}
    if "step_type" not in cols:
        op.add_column(
            "workflow_steps",
            sa.Column(
                "step_type", sa.String(16), nullable=False, server_default="agent"
            ),
        )
    if "code" not in cols:
        op.add_column("workflow_steps", sa.Column("code", sa.Text, nullable=True))


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    cols = {c["name"] for c in inspector.get_columns("workflow_steps")}
    if "code" in cols:
        op.drop_column("workflow_steps", "code")
    if "step_type" in cols:
        op.drop_column("workflow_steps", "step_type")
