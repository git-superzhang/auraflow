"""P3 API Key、用量、成本与调用方归因。

Revision ID: p91a2b3c4d5e6
Revises: p90a2b3c4d5e6
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "p91a2b3c4d5e6"
down_revision = "p90a2b3c4d5e6"
branch_labels = None
depends_on = None


def _add_columns(table: str, columns: list[sa.Column]) -> None:
    inspector = sa.inspect(op.get_bind())
    existing = {column["name"] for column in inspector.get_columns(table)}
    for column in columns:
        if column.name not in existing:
            op.add_column(table, column)


def upgrade() -> None:
    tables = set(sa.inspect(op.get_bind()).get_table_names())
    if "api_keys" not in tables:
        op.create_table(
            "api_keys",
            sa.Column("id", sa.String(32), primary_key=True),
            sa.Column("name", sa.String(128), nullable=False),
            sa.Column("key_prefix", sa.String(16), nullable=False),
            sa.Column("key_hash", sa.String(64), nullable=False, unique=True),
            sa.Column("subject", sa.String(128), nullable=False, server_default=""),
            sa.Column("tenant_id", sa.String(64), nullable=False, server_default="default"),
            sa.Column("scopes_json", sa.Text, nullable=False, server_default="[]"),
            sa.Column("allowed_models_json", sa.Text, nullable=False, server_default="[]"),
            sa.Column("allowed_agents_json", sa.Text, nullable=False, server_default="[]"),
            sa.Column("allowed_workflows_json", sa.Text, nullable=False, server_default="[]"),
            sa.Column("allowed_tasks_json", sa.Text, nullable=False, server_default="[]"),
            sa.Column("allowed_tenants_json", sa.Text, nullable=False, server_default="[]"),
            sa.Column("enabled", sa.Boolean, nullable=False, server_default="1"),
            sa.Column("expires_at", sa.String(32), nullable=True),
            sa.Column("last_used_at", sa.String(32), nullable=True),
            sa.Column("rpm_limit", sa.Integer, nullable=False, server_default="0"),
            sa.Column("tpm_limit", sa.Integer, nullable=False, server_default="0"),
            sa.Column("concurrent_limit", sa.Integer, nullable=False, server_default="0"),
            sa.Column("token_budget", sa.BigInteger, nullable=False, server_default="0"),
            sa.Column("budget_amount", sa.Float, nullable=False, server_default="0"),
            sa.Column("budget_period", sa.String(16), nullable=False, server_default="month"),
            sa.Column("budget_policy", sa.String(24), nullable=False, server_default="reject"),
            sa.Column("spent_tokens", sa.BigInteger, nullable=False, server_default="0"),
            sa.Column("spent_amount", sa.Float, nullable=False, server_default="0"),
            sa.Column("budget_period_start", sa.String(32), nullable=True),
            sa.Column("created_at", sa.String(32), nullable=False),
            sa.Column("updated_at", sa.String(32), nullable=False),
            sa.Column("revoked_at", sa.String(32), nullable=True),
        )
        op.create_index("idx_api_keys_prefix", "api_keys", ["key_prefix"])
        op.create_index("idx_api_keys_enabled", "api_keys", ["enabled"])

    if "api_usage" not in tables:
        op.create_table(
            "api_usage",
            sa.Column("id", sa.String(32), primary_key=True),
            sa.Column("api_key_id", sa.String(32), nullable=False),
            sa.Column("request_id", sa.String(64), nullable=True),
            sa.Column("operation", sa.String(32), nullable=False),
            sa.Column("status_code", sa.Integer, nullable=False, server_default="0"),
            sa.Column("tokens", sa.Integer, nullable=False, server_default="0"),
            sa.Column("amount", sa.Float, nullable=False, server_default="0"),
            sa.Column("estimated", sa.Boolean, nullable=False, server_default="0"),
            sa.Column("run_id", sa.String(32), nullable=True),
            sa.Column("task_id", sa.String(32), nullable=True),
            sa.Column("registry_key", sa.String(64), nullable=True),
            sa.Column("error_code", sa.String(64), nullable=True),
            sa.Column("elapsed_ms", sa.Integer, nullable=False, server_default="0"),
            sa.Column("ts", sa.String(32), nullable=False),
        )
        op.create_index("idx_api_usage_key_ts", "api_usage", ["api_key_id", "ts"])
        op.create_index("idx_api_usage_request", "api_usage", ["request_id"])
        op.create_index("idx_api_usage_run", "api_usage", ["run_id"])

    if "webhook_endpoints" not in tables:
        op.create_table(
            "webhook_endpoints",
            sa.Column("id", sa.String(32), primary_key=True),
            sa.Column("name", sa.String(128), nullable=False),
            sa.Column("url", sa.Text, nullable=False),
            sa.Column("secret", sa.String(128), nullable=False),
            sa.Column("events_json", sa.Text, nullable=False, server_default="[]"),
            sa.Column("enabled", sa.Boolean, nullable=False, server_default="1"),
            sa.Column("created_at", sa.String(32), nullable=False),
            sa.Column("updated_at", sa.String(32), nullable=False),
        )
    if "event_outbox" not in tables:
        op.create_table(
            "event_outbox",
            sa.Column("id", sa.String(32), primary_key=True),
            sa.Column("event_type", sa.String(64), nullable=False),
            sa.Column("resource_type", sa.String(32), nullable=False),
            sa.Column("resource_id", sa.String(32), nullable=False),
            sa.Column("api_key_id", sa.String(32), nullable=True),
            sa.Column("payload_json", sa.Text, nullable=False, server_default="{}"),
            sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
            sa.Column("available_at", sa.String(32), nullable=False),
            sa.Column("created_at", sa.String(32), nullable=False),
            sa.Column("delivered_at", sa.String(32), nullable=True),
        )
        op.create_index("idx_outbox_status_available", "event_outbox", ["status", "available_at"])
        op.create_index("idx_outbox_resource", "event_outbox", ["resource_type", "resource_id"])
    if "webhook_deliveries" not in tables:
        op.create_table(
            "webhook_deliveries",
            sa.Column("id", sa.String(32), primary_key=True),
            sa.Column("endpoint_id", sa.String(32), nullable=False),
            sa.Column("event_id", sa.String(32), nullable=False),
            sa.Column("attempt", sa.Integer, nullable=False, server_default="0"),
            sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
            sa.Column("next_retry_at", sa.String(32), nullable=True),
            sa.Column("response_status", sa.Integer, nullable=True),
            sa.Column("last_error", sa.Text, nullable=True),
            sa.Column("created_at", sa.String(32), nullable=False),
            sa.Column("updated_at", sa.String(32), nullable=False),
        )
        op.create_index("idx_webhook_delivery_status", "webhook_deliveries", ["status", "next_retry_at"])
        op.create_index("idx_webhook_delivery_event", "webhook_deliveries", ["event_id"])

    _add_columns(
        "tasks",
        [
            sa.Column("api_key_id", sa.String(32), nullable=True),
        ],
    )
    _add_columns(
        "workflow_runs",
        [
            sa.Column("api_key_id", sa.String(32), nullable=True),
            sa.Column("idempotency_key", sa.String(160), nullable=True),
        ],
    )
    inspector = sa.inspect(op.get_bind())
    indexes = {idx["name"] for idx in inspector.get_indexes("workflow_runs")}
    if "uq_workflow_runs_api_idempotency" not in indexes:
        op.create_index(
            "uq_workflow_runs_api_idempotency",
            "workflow_runs",
            ["api_key_id", "idempotency_key"],
            unique=True,
        )
    _add_columns(
        "route_log",
        [
            sa.Column("api_key_id", sa.String(32), nullable=True),
            sa.Column("request_id", sa.String(64), nullable=True),
            sa.Column("tokens", sa.Integer, nullable=False, server_default="0"),
        ],
    )
    _add_columns(
        "model_registry",
        [
            sa.Column("input_cost_per_million", sa.Float, nullable=False, server_default="0"),
            sa.Column("output_cost_per_million", sa.Float, nullable=False, server_default="0"),
        ],
    )
    _add_columns(
        "model_call_log",
        [
            sa.Column("api_key_id", sa.String(32), nullable=True),
            sa.Column("subject", sa.String(128), nullable=True),
            sa.Column("estimated", sa.Boolean, nullable=False, server_default="0"),
            sa.Column("cost_amount", sa.Float, nullable=False, server_default="0"),
        ],
    )


def downgrade() -> None:
    for table, columns in {
        "model_call_log": ["cost_amount", "estimated", "subject", "api_key_id"],
        "model_registry": ["output_cost_per_million", "input_cost_per_million"],
        "route_log": ["tokens", "request_id", "api_key_id"],
        "tasks": ["api_key_id"],
        "workflow_runs": ["idempotency_key", "api_key_id"],
    }.items():
        existing = {column["name"] for column in sa.inspect(op.get_bind()).get_columns(table)}
        for name in columns:
            if name in existing:
                op.drop_column(table, name)
    op.drop_table("webhook_deliveries")
    op.drop_table("event_outbox")
    op.drop_table("webhook_endpoints")
    op.drop_table("api_usage")
    op.drop_table("api_keys")
