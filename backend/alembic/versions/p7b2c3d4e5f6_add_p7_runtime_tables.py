"""P7 批处理 + 调度 + Agent 配置 + Prompt 资产。

Revision ID: p7b2c3d4e5f6
Revises: p7a1b2c3d4e5
Create Date: 2026-12-02

新增表：batch_items / schedules / agent_configs / prompts
既有表增列：tasks(source/schedule_id/agent_config_id/progress_json/partial)
           runs(model_overrides_json)
           model_providers(max_concurrency/queue_timeout_s/max_queue_size)
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "p7b2c3d4e5f6"
down_revision: str | None = "p7a1b2c3d4e5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ---- 既有表增列 ----

    # tasks
    try:
        op.add_column("tasks", sa.Column("source", sa.String(length=16), nullable=True, server_default=""))
    except Exception:
        pass
    try:
        op.add_column("tasks", sa.Column("schedule_id", sa.String(length=32), nullable=True))
    except Exception:
        pass
    try:
        op.add_column("tasks", sa.Column("agent_config_id", sa.String(length=64), nullable=True))
    except Exception:
        pass
    try:
        op.add_column("tasks", sa.Column("progress_json", sa.Text(), nullable=True))
    except Exception:
        pass
    try:
        op.add_column("tasks", sa.Column("partial", sa.Boolean(), nullable=False, server_default="0"))
    except Exception:
        pass

    # runs
    try:
        op.add_column("runs", sa.Column("model_overrides_json", sa.Text(), nullable=True))
    except Exception:
        pass

    # model_providers
    try:
        op.add_column("model_providers", sa.Column("max_concurrency", sa.Integer(), nullable=True))
    except Exception:
        pass
    try:
        op.add_column("model_providers", sa.Column("queue_timeout_s", sa.Float(), nullable=True))
    except Exception:
        pass
    try:
        op.add_column("model_providers", sa.Column("max_queue_size", sa.Integer(), nullable=True))
    except Exception:
        pass

    # ---- 新增表 ----

    op.create_table(
        "batch_items",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("task_id", sa.String(length=32), nullable=False),
        sa.Column("item_key", sa.String(length=256), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="pending"),
        sa.Column("output_json", sa.Text(), nullable=False, server_default=""),
        sa.Column("error", sa.Text(), nullable=False, server_default=""),
        sa.Column("retry_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.String(length=32), nullable=False, server_default=""),
        sa.Column("updated_at", sa.String(length=32), nullable=False, server_default=""),
        sa.ForeignKeyConstraint(["task_id"], ["tasks.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("idx_batch_items_task_status", "batch_items", ["task_id", "status"])

    op.create_table(
        "schedules",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("agent_id", sa.String(length=64), nullable=False),
        sa.Column("config_key", sa.String(length=64), nullable=True),
        sa.Column("cron", sa.String(length=64), nullable=False),
        sa.Column("window_start", sa.String(length=8), nullable=True),
        sa.Column("window_end", sa.String(length=8), nullable=True),
        sa.Column("tier", sa.String(length=16), nullable=False, server_default="scheduled"),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("timeout_s", sa.Integer(), nullable=False, server_default="600"),
        sa.Column("input_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="active"),
        sa.Column("source", sa.String(length=16), nullable=False, server_default="manual"),
        sa.Column("next_run_at", sa.String(length=32), nullable=True),
        sa.Column("last_run_at", sa.String(length=32), nullable=True),
        sa.Column("last_task_id", sa.String(length=32), nullable=True),
        sa.Column("created_at", sa.String(length=32), nullable=False, server_default=""),
        sa.Column("updated_at", sa.String(length=32), nullable=False, server_default=""),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("idx_schedules_status", "schedules", ["status"])

    op.create_table(
        "agent_configs",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("agent_id", sa.String(length=64), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False, server_default="builtin"),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default="1"),
        sa.Column("defaults_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("model_overrides_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("schedule_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("tier", sa.String(length=16), nullable=False, server_default="scheduled"),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("timeout_s", sa.Integer(), nullable=False, server_default="600"),
        sa.Column("dataset_default", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("created_at", sa.String(length=32), nullable=False, server_default=""),
        sa.Column("updated_at", sa.String(length=32), nullable=False, server_default=""),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("key"),
    )
    op.create_index("idx_agent_configs_agent", "agent_configs", ["agent_id"])

    op.create_table(
        "prompts",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("agent_id", sa.String(length=64), nullable=True),
        sa.Column("template", sa.Text(), nullable=False),
        sa.Column("variables_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("tags", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("created_at", sa.String(length=32), nullable=False, server_default=""),
        sa.Column("updated_at", sa.String(length=32), nullable=False, server_default=""),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("key"),
    )
    op.create_index("idx_prompts_agent", "prompts", ["agent_id"])


def downgrade() -> None:
    op.drop_index("idx_prompts_agent", table_name="prompts")
    op.drop_table("prompts")
    op.drop_index("idx_agent_configs_agent", table_name="agent_configs")
    op.drop_table("agent_configs")
    op.drop_index("idx_schedules_status", table_name="schedules")
    op.drop_table("schedules")
    op.drop_index("idx_batch_items_task_status", table_name="batch_items")
    op.drop_table("batch_items")
