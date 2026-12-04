"""P6：模型提供商 + 模型注册中心。

Revision ID: a7b8c9d0e1f2
Revises: b7c8d9e0f1a2

一次到位：建两张表，并从 .env 的 Ollama 地址与 models.properties 存量 profile
seed 出首批 Provider / 注册模型。之后模型清单以数据库为唯一真相源。
"""

from __future__ import annotations

import os
from pathlib import Path

import sqlalchemy as sa
from alembic import op

revision: str = "a7b8c9d0e1f2"
down_revision: str | None = "b7c8d9e0f1a2"
branch_labels = None
depends_on = None


def _parse_properties(path: Path) -> dict[str, str]:
    data: dict[str, str] = {}
    if not path.is_file():
        return data
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("!") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        data[key.strip()] = value.strip()
    return data


def _provider_id(conn, key: str) -> int | None:
    row = conn.execute(
        sa.text("SELECT id FROM model_providers WHERE key = :key"), {"key": key}
    ).fetchone()
    return int(row[0]) if row else None


def _insert_provider(conn, key: str, name: str, ptype: str, base_url: str) -> int:
    existing = _provider_id(conn, key)
    if existing is not None:
        return existing
    conn.execute(
        sa.text(
            "INSERT INTO model_providers (key, name, type, base_url, enabled, timeout_s, health,"
            " created_at, updated_at) VALUES (:key, :name, :type, :base_url, 1, 60.0, 'unknown',"
            " datetime('now'), datetime('now'))"
        ),
        {"key": key, "name": name, "type": ptype, "base_url": base_url},
    )
    return int(_provider_id(conn, key) or 0)


def _seed() -> None:
    conn = op.get_bind()
    chat_url = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/")
    embed_url = os.getenv("OLLAMA_EMBED_BASE_URL", chat_url).rstrip("/")
    chat_pid = _insert_provider(conn, "local-ollama", "本地 Ollama（对话）", "ollama", chat_url)
    embed_pid = (
        chat_pid
        if embed_url == chat_url
        else _insert_provider(conn, "local-ollama-embed", "本地 Ollama（向量）", "ollama", embed_url)
    )
    llamacpp_url = (os.getenv("LLAMACPP_BASE_URL") or "").rstrip("/")
    if llamacpp_url:
        _insert_provider(conn, "local-llamacpp", "本地 llama.cpp（vulkan）", "llamacpp", llamacpp_url)

    config_dir = Path(__file__).resolve().parents[2] / "config"
    props = _parse_properties(config_dir / "models.properties")
    profiles: dict[str, dict[str, str]] = {}
    for key, value in props.items():
        parts = key.split(".", 2)
        if len(parts) == 3 and parts[0] == "model":
            profiles.setdefault(parts[1], {})[parts[2]] = value

    for profile_key, raw in profiles.items():
        name = raw.get("name")
        if not name:
            continue
        slot = int(raw.get("slot", "3"))
        role = "embedding" if slot == 2 else ("fast" if slot == 1 else "general")
        if "embed" in name and slot != 1:
            role = "embedding"
        pid = embed_pid if role == "embedding" else chat_pid
        dim = None
        if role == "embedding":
            lowered = name.lower()
            dim = 1024 if "m3" in lowered else 768
        capabilities = "embed" if role == "embedding" else "chat,stream"
        tags = raw.get("tags", "")
        tags_json = "[" + ",".join(f'"{tag.strip()}"' for tag in tags.split(",") if tag.strip()) + "]"
        conn.execute(
            sa.text(
                "INSERT OR IGNORE INTO model_registry"
                " (key, provider_id, model_id, display_name, role, tags_json, enabled,"
                "  params_b, quant, dim, capabilities, temperature, max_tokens, keep_alive,"
                "  created_at, updated_at)"
                " VALUES (:key, :pid, :model_id, :display_name, :role, :tags_json, 1,"
                "  NULL, NULL, :dim, :caps, :temperature, :max_tokens, :keep_alive,"
                "  datetime('now'), datetime('now'))"
            ),
            {
                "key": profile_key,
                "pid": pid,
                "model_id": name,
                "display_name": profile_key,
                "role": role,
                "tags_json": tags_json,
                "dim": dim,
                "caps": capabilities,
                "temperature": float(raw["temperature"]) if raw.get("temperature") else None,
                "max_tokens": int(raw["num_predict"]) if raw.get("num_predict") else None,
                "keep_alive": raw.get("keep_alive"),
            },
        )


def upgrade() -> None:
    op.create_table(
        "model_providers",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("key", sa.String(length=64), nullable=False, unique=True),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("type", sa.String(length=32), nullable=False),
        sa.Column("base_url", sa.Text(), nullable=False),
        sa.Column("api_key", sa.Text(), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default="1"),
        sa.Column("timeout_s", sa.Float(), nullable=False, server_default="60.0"),
        sa.Column("extra_json", sa.Text(), nullable=True),
        sa.Column("health", sa.String(length=16), nullable=False, server_default="unknown"),
        sa.Column("last_check_at", sa.String(length=32), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.String(length=32), nullable=False, server_default=""),
        sa.Column("updated_at", sa.String(length=32), nullable=False, server_default=""),
    )
    op.create_table(
        "model_registry",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("key", sa.String(length=64), nullable=False, unique=True),
        sa.Column(
            "provider_id",
            sa.Integer(),
            sa.ForeignKey("model_providers.id"),
            nullable=False,
        ),
        sa.Column("model_id", sa.String(length=128), nullable=False),
        sa.Column("display_name", sa.String(length=128), nullable=False),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("tags_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default="1"),
        sa.Column("context", sa.Integer(), nullable=True),
        sa.Column("params_b", sa.Float(), nullable=True),
        sa.Column("quant", sa.String(length=32), nullable=True),
        sa.Column("dim", sa.Integer(), nullable=True),
        sa.Column("capabilities", sa.Text(), nullable=False, server_default="chat,stream"),
        sa.Column("temperature", sa.Float(), nullable=True),
        sa.Column("max_tokens", sa.Integer(), nullable=True),
        sa.Column("keep_alive", sa.String(length=32), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", sa.String(length=32), nullable=False, server_default=""),
        sa.Column("updated_at", sa.String(length=32), nullable=False, server_default=""),
        sa.UniqueConstraint("provider_id", "model_id", name="uq_registry_provider_model"),
    )
    op.create_index("idx_registry_role", "model_registry", ["role"])
    op.create_index("idx_registry_provider", "model_registry", ["provider_id"])
    _seed()


def downgrade() -> None:
    op.drop_index("idx_registry_provider", table_name="model_registry")
    op.drop_index("idx_registry_role", table_name="model_registry")
    op.drop_table("model_registry")
    op.drop_table("model_providers")
