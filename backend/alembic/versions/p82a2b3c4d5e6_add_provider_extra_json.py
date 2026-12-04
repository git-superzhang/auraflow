"""模型注册：Provider-specific 额外请求参数。

Revision ID: p82a2b3c4d5e6
Revises: p81a2b3c4d5e6
Create Date: 2026-12-03

model_registry 表增列 provider_extra_json。
用于云端 Provider（千问/Anthropic 等）透传请求级特殊参数：
qwen4-max {"enable_thinking": true} / Anthropic {"budget_tokens": 16000} 等。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "p82a2b3c4d5e6"
down_revision: str | None = "p81a2b3c4d5e6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    try:
        op.add_column(
            "model_registry",
            sa.Column("provider_extra_json", sa.Text, nullable=True),
        )
    except Exception:
        # 列已存在时静默跳过（幂等）
        pass


def downgrade() -> None:
    try:
        op.drop_column("model_registry", "provider_extra_json")
    except Exception:
        pass
