"""P2 租约队列、Run/WorkflowRun 心跳与步骤执行记录。

Revision ID: p90a2b3c4d5e6
Revises: p89a2b3c4d5e6
Create Date: 2026-12-03

- tasks：available_at / lease / heartbeat / attempt / cancel_requested / 幂等域
- runs：lease / heartbeat / cancel_requested
- workflow_runs：current_step_seq / lease / heartbeat / cancel / attempt
- 新表 workflow_step_runs
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "p90a2b3c4d5e6"
down_revision: str | None = "p89a2b3c4d5e6"
branch_labels = None
depends_on = None


def _add_columns(table: str, columns: list[sa.Column]) -> None:
    inspector = sa.inspect(op.get_bind())
    existing = {c["name"] for c in inspector.get_columns(table)}
    for column in columns:
        if column.name not in existing:
            op.add_column(table, column)


def upgrade() -> None:
    _add_columns(
        "tasks",
        [
            sa.Column("available_at", sa.String(length=32), nullable=True),
            sa.Column("lease_owner", sa.String(length=128), nullable=True),
            sa.Column("lease_expires_at", sa.String(length=32), nullable=True),
            sa.Column("heartbeat_at", sa.String(length=32), nullable=True),
            sa.Column("attempt", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="4"),
            sa.Column("last_error", sa.String(length=64), nullable=True),
            sa.Column("cancel_requested", sa.Boolean(), nullable=False, server_default="0"),
            sa.Column(
                "idempotency_scope", sa.String(length=64), nullable=False,
                server_default="default",
            ),
            sa.Column("request_hash", sa.String(length=64), nullable=True),
        ],
    )
    _add_columns(
        "runs",
        [
            sa.Column("lease_owner", sa.String(length=128), nullable=True),
            sa.Column("lease_expires_at", sa.String(length=32), nullable=True),
            sa.Column("heartbeat_at", sa.String(length=32), nullable=True),
            sa.Column("cancel_requested", sa.Boolean(), nullable=False, server_default="0"),
        ],
    )
    _add_columns(
        "workflow_runs",
        [
            sa.Column("current_step_seq", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("lease_owner", sa.String(length=128), nullable=True),
            sa.Column("lease_expires_at", sa.String(length=32), nullable=True),
            sa.Column("heartbeat_at", sa.String(length=32), nullable=True),
            sa.Column("cancel_requested", sa.Boolean(), nullable=False, server_default="0"),
            sa.Column("attempt", sa.Integer(), nullable=False, server_default="1"),
        ],
    )

    inspector = sa.inspect(op.get_bind())
    indexes = {idx["name"] for idx in inspector.get_indexes("tasks")}
    if "idx_tasks_lease" not in indexes:
        op.create_index("idx_tasks_lease", "tasks", ["status", "lease_expires_at"])
    if "idx_tasks_available" not in indexes:
        op.create_index("idx_tasks_available", "tasks", ["status", "available_at"])

    tables = set(inspector.get_table_names())
    if "workflow_step_runs" not in tables:
        op.create_table(
            "workflow_step_runs",
            sa.Column("id", sa.String(length=32), nullable=False),
            sa.Column("workflow_run_id", sa.String(length=32), nullable=False),
            sa.Column("seq", sa.Integer(), nullable=False),
            sa.Column("step_type", sa.String(length=16), nullable=False, server_default="agent"),
            sa.Column("agent_id", sa.String(length=64), nullable=False, server_default=""),
            sa.Column("task_id", sa.String(length=32), nullable=True),
            sa.Column("status", sa.String(length=16), nullable=False, server_default="pending"),
            sa.Column("input_json", sa.Text(), nullable=False, server_default="{}"),
            sa.Column("output_json", sa.Text(), nullable=True),
            sa.Column("error", sa.Text(), nullable=True),
            sa.Column("attempt", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("started_at", sa.String(length=32), nullable=True),
            sa.Column("finished_at", sa.String(length=32), nullable=True),
            sa.Column("duration_ms", sa.Integer(), nullable=False, server_default="0"),
            sa.PrimaryKeyConstraint("id"),
            sa.ForeignKeyConstraint(["workflow_run_id"], ["workflow_runs.id"]),
            sa.UniqueConstraint("workflow_run_id", "seq", name="uq_workflow_step_runs_seq"),
        )
        op.create_index(
            "idx_workflow_step_runs_run", "workflow_step_runs", ["workflow_run_id"]
        )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    if "workflow_step_runs" in tables:
        op.drop_table("workflow_step_runs")
    indexes = {idx["name"] for idx in sa.inspect(op.get_bind()).get_indexes("tasks")}
    if "idx_tasks_available" in indexes:
        op.drop_index("idx_tasks_available", table_name="tasks")
    if "idx_tasks_lease" in indexes:
        op.drop_index("idx_tasks_lease", table_name="tasks")
    for table, names in {
        "workflow_runs": [
            "attempt", "cancel_requested", "heartbeat_at", "lease_expires_at",
            "lease_owner", "current_step_seq",
        ],
        "runs": ["cancel_requested", "heartbeat_at", "lease_expires_at", "lease_owner"],
        "tasks": [
            "request_hash", "idempotency_scope", "cancel_requested", "last_error",
            "max_attempts", "attempt", "heartbeat_at", "lease_expires_at",
            "lease_owner", "available_at",
        ],
    }.items():
        cols = {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}
        for name in names:
            if name in cols:
                op.drop_column(table, name)
