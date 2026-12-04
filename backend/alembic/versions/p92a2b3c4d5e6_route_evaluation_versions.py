"""P4 路由评测集、评测运行、配置版本与灰度规则。

Revision ID: p92a2b3c4d5e6
Revises: p91a2b3c4d5e6
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "p92a2b3c4d5e6"
down_revision = "p91a2b3c4d5e6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    task_columns = {column["name"] for column in inspector.get_columns("tasks")}
    if "prompt_id" not in task_columns:
        op.add_column("tasks", sa.Column("prompt_id", sa.String(32), nullable=True))
    if "prompt_version" not in task_columns:
        op.add_column("tasks", sa.Column("prompt_version", sa.Integer, nullable=True))
    if "route_evaluation_sets" not in tables:
        op.create_table(
            "route_evaluation_sets",
            sa.Column("id", sa.String(32), primary_key=True),
            sa.Column("name", sa.String(128), nullable=False),
            sa.Column("task", sa.String(64), nullable=False, server_default="general_chat"),
            sa.Column("sample_count", sa.Integer, nullable=False, server_default="0"),
            sa.Column("source", sa.String(32), nullable=False, server_default="manual"),
            sa.Column("created_at", sa.String(32), nullable=False),
        )
    if "route_evaluation_samples" not in tables:
        op.create_table(
            "route_evaluation_samples",
            sa.Column("id", sa.String(32), primary_key=True),
            sa.Column("evaluation_set_id", sa.String(32), nullable=False),
            sa.Column("input_text", sa.Text, nullable=False),
            sa.Column("expected_label", sa.String(64), nullable=False),
            sa.Column("tags_json", sa.Text, nullable=False, server_default="[]"),
            sa.Column("source", sa.String(32), nullable=False, server_default="import"),
        )
        op.create_index("idx_eval_samples_set", "route_evaluation_samples", ["evaluation_set_id"])
    if "route_evaluation_runs" not in tables:
        op.create_table(
            "route_evaluation_runs",
            sa.Column("id", sa.String(32), primary_key=True),
            sa.Column("evaluation_set_id", sa.String(32), nullable=False),
            sa.Column("config_version_id", sa.String(32), nullable=True),
            sa.Column("status", sa.String(16), nullable=False, server_default="running"),
            sa.Column("metrics_json", sa.Text, nullable=False, server_default="{}"),
            sa.Column("results_json", sa.Text, nullable=False, server_default="[]"),
            sa.Column("created_at", sa.String(32), nullable=False),
            sa.Column("finished_at", sa.String(32), nullable=True),
        )
    if "router_config_versions" not in tables:
        op.create_table(
            "router_config_versions",
            sa.Column("id", sa.String(32), primary_key=True),
            sa.Column("version", sa.Integer, nullable=False, unique=True),
            sa.Column("snapshot_json", sa.Text, nullable=False, server_default="{}"),
            sa.Column("diff_json", sa.Text, nullable=False, server_default="{}"),
            sa.Column("operator", sa.String(128), nullable=False, server_default="admin"),
            sa.Column("source", sa.String(32), nullable=False, server_default="manual"),
            sa.Column("created_at", sa.String(32), nullable=False),
        )
    if "router_shadow_log" not in tables:
        op.create_table(
            "router_shadow_log",
            sa.Column("id", sa.String(32), primary_key=True),
            sa.Column("task", sa.String(64), nullable=False),
            sa.Column("request_hash", sa.String(64), nullable=False),
            sa.Column("candidate_version", sa.Integer, nullable=True),
            sa.Column("stable_result_json", sa.Text, nullable=False, server_default="{}"),
            sa.Column("candidate_result_json", sa.Text, nullable=False, server_default="{}"),
            sa.Column("created_at", sa.String(32), nullable=False),
        )
    if "router_rollout_rules" not in tables:
        op.create_table(
            "router_rollout_rules",
            sa.Column("id", sa.String(32), primary_key=True),
            sa.Column("task", sa.String(64), nullable=False, unique=True),
            sa.Column("mode", sa.String(16), nullable=False, server_default="stable"),
            sa.Column("candidate_version", sa.Integer, nullable=True),
            sa.Column("percentage", sa.Integer, nullable=False, server_default="0"),
            sa.Column("updated_at", sa.String(32), nullable=False),
        )


def downgrade() -> None:
    op.drop_column("tasks", "prompt_version")
    op.drop_column("tasks", "prompt_id")
    op.drop_table("router_rollout_rules")
    op.drop_table("router_config_versions")
    op.drop_table("router_shadow_log")
    op.drop_table("route_evaluation_runs")
    op.drop_index("idx_eval_samples_set", table_name="route_evaluation_samples")
    op.drop_table("route_evaluation_samples")
    op.drop_table("route_evaluation_sets")
