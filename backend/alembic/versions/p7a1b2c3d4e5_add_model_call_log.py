"""P7：模型调用日志表 + SQLite auto_vacuum=INCREMENTAL。

Revision ID: p7a1b2c3d4e5
Revises: a7b8c9d0e1f2
Create Date: 2026-12-02

P7 §5.7：model_call_log 每次模型调用一条摘要 + 全文文件。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "p7a1b2c3d4e5"
down_revision: str | None = "a7b8c9d0e1f2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # SQLite auto_vacuum=INCREMENTAL（新库生效，存量需运维一次 VACUUM）
    conn = op.get_bind()
    conn.execute(sa.text("PRAGMA auto_vacuum = 2"))

    op.create_table(
        "model_call_log",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("call_id", sa.String(length=32), nullable=False, unique=True),
        sa.Column("ts_queued", sa.String(length=32), nullable=False, server_default=""),
        sa.Column("ts_started", sa.String(length=32), nullable=True),
        sa.Column("ts_finished", sa.String(length=32), nullable=True),
        sa.Column("source", sa.String(length=16), nullable=False, server_default="system"),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="2"),
        sa.Column("request_id", sa.String(length=32), nullable=True),
        sa.Column("message_id", sa.String(length=32), nullable=True),
        sa.Column("task_id", sa.String(length=32), nullable=True),
        sa.Column("run_id", sa.String(length=32), nullable=True),
        sa.Column("agent_id", sa.String(length=64), nullable=True),
        sa.Column("target", sa.String(length=64), nullable=False),
        sa.Column("registry_key", sa.String(length=64), nullable=True),
        sa.Column("provider_key", sa.String(length=64), nullable=False),
        sa.Column("model_id", sa.String(length=128), nullable=True),
        sa.Column("op", sa.String(length=16), nullable=False, server_default="chat"),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="ok"),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("error_type", sa.String(length=64), nullable=True),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("queue_wait_ms", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("ttft_ms", sa.Integer(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("prompt_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("completion_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("tokens_per_sec", sa.Float(), nullable=True),
        sa.Column("batch_size", sa.Integer(), nullable=True),
        sa.Column("prompt_preview", sa.Text(), nullable=False, server_default=""),
        sa.Column("output_preview", sa.Text(), nullable=False, server_default=""),
        sa.Column("options_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("detail_ref", sa.String(length=255), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("idx_call_log_ts", "model_call_log", ["ts_started"])
    op.create_index("idx_call_log_run", "model_call_log", ["run_id"])
    op.create_index("idx_call_log_registry_status", "model_call_log", ["registry_key", "status"])


def downgrade() -> None:
    op.drop_index("idx_call_log_registry_status", table_name="model_call_log")
    op.drop_index("idx_call_log_run", table_name="model_call_log")
    op.drop_index("idx_call_log_ts", table_name="model_call_log")
    op.drop_table("model_call_log")
