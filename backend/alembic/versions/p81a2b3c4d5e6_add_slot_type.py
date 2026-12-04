"""模型槽口类型 + 生命周期管理。

Revision ID: p81a2b3c4d5e6
Revises: p7b2c3d4e5f6
Create Date: 2026-12-02

model_registry 表增列 slot_type（resident 常驻 / exclusive 互斥槽）。
互斥槽通过 ExclusiveSlotTracker 实现容量受限（默认 2）+ LRU 自动踢除。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "p81a2b3c4d5e6"
down_revision: str | None = "p7b2c3d4e5f6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    try:
        op.add_column(
            "model_registry",
            sa.Column(
                "slot_type",
                sa.String(length=16),
                nullable=False,
                server_default="resident",
            ),
        )
    except Exception:
        # 列已存在时静默跳过（幂等）
        pass


def downgrade() -> None:
    try:
        op.drop_column("model_registry", "slot_type")
    except Exception:
        pass
