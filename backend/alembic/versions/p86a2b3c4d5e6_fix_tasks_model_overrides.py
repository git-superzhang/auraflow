# 职责：补齐 tasks.model_overrides_json 列（p85 迁移在部分库上未生效，版本号已 stamp 导致列缺失）
# 依赖：alembic / sqlalchemy，基于 p85a2b3c4d5e6
# 关系：修复 Worker.recover 启动时 "no such column: tasks.model_overrides_json" 报错
"""补齐 tasks.model_overrides_json 列。

Revision ID: p86a2b3c4d5e6
Revises: p85a2b3c4d5e6
Create Date: 2026-12-03
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "p86a2b3c4d5e6"
down_revision: str | None = "p85a2b3c4d5e6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 为什么：p85 中该列的 add_column 被 try/except 静默吞掉，部分库缺失此列，需按实际表结构判断后补齐
    inspector = sa.inspect(op.get_bind())
    cols = {c["name"] for c in inspector.get_columns("tasks")}
    if "model_overrides_json" not in cols:
        op.add_column("tasks", sa.Column("model_overrides_json", sa.Text, nullable=True))


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    cols = {c["name"] for c in inspector.get_columns("tasks")}
    if "model_overrides_json" in cols:
        op.drop_column("tasks", "model_overrides_json")
