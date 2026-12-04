"""Agent 配置收敛：params_json 取代散落的 defaults_json / dataset_default。

Revision ID: p83a2b3c4d5e6
Revises: p82a2b3c4d5e6
Create Date: 2026-12-03

P8 重构 agent_configs：
- 新增 params_json（业务参数，由 AgentManifest.config_schema 描述）。
- 数据迁移：defaults_json → params_json（JSON 解码/编码），dataset_default 合入 params_json。
- 保留 defaults_json 一段时间供 fallback；dataset_default 标记 deprecated。
"""

from __future__ import annotations

import json

import sqlalchemy as sa
from alembic import op

revision: str = "p83a2b3c4d5e6"
down_revision: str | None = "p82a2b3c4d5e6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 1. 加列
    op.add_column(
        "agent_configs",
        sa.Column("params_json", sa.Text(), nullable=False, server_default="{}"),
    )

    # 2. 数据迁移：defaults_json + dataset_default 合并为 params_json
    # SQLite：UPDATE agent_configs SET params_json = defaults_json（先简单等义）
    conn = op.get_bind()
    rows = conn.execute(sa.text("SELECT id, defaults_json, dataset_default FROM agent_configs")).fetchall()
    for row in rows:
        cfg_id, defaults_raw, dataset_raw = row
        try:
            defaults = json.loads(defaults_raw) if defaults_raw else {}
        except Exception:
            defaults = {}
        try:
            dataset = json.loads(dataset_raw) if dataset_raw else {}
        except Exception:
            dataset = {}
        # 优先用 dataset 字段（部分 Agent 如 web_search 的 urls 放在这里），然后 defaults 覆盖
        merged = {**dataset, **defaults}
        new_params = json.dumps(merged, ensure_ascii=False)
        conn.execute(
            sa.text("UPDATE agent_configs SET params_json = :p WHERE id = :id"),
            {"id": cfg_id, "p": new_params},
        )


def downgrade() -> None:
    op.drop_column("agent_configs", "params_json")
