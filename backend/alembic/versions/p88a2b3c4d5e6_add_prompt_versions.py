"""Prompt 历史版本快照。

Revision ID: p88a2b3c4d5e6
Revises: p87a2b3c4d5e6
Create Date: 2026-12-03

新增 prompt_versions 表：Prompt 更新/回滚时保存旧版本，支持历史查看与回滚。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "p88a2b3c4d5e6"
down_revision: str | None = "p87a2b3c4d5e6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "prompt_versions",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("prompt_id", sa.String(length=32), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("template", sa.Text(), nullable=False),
        sa.Column("variables_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("tags", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("created_at", sa.String(length=32), nullable=False, server_default=""),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["prompt_id"], ["prompts.id"]),
        sa.UniqueConstraint("prompt_id", "version", name="uq_prompt_versions"),
    )
    op.create_index(
        "idx_prompt_versions_prompt", "prompt_versions", ["prompt_id"]
    )


def downgrade() -> None:
    op.drop_index("idx_prompt_versions_prompt", table_name="prompt_versions")
    op.drop_table("prompt_versions")
