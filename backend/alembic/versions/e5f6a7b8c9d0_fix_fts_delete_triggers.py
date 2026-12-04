"""修复 FTS5 触发器：改用显式 rowid 同步删除/更新

原触发器使用 external-content 语法（INSERT ... VALUES('delete', ...)），
但 chunks_fts 是以普通 contentful fts5 创建（含 chunks_fts_content 影子表），
导致任何 chunks 删除都抛 `SQL logic error`，文档删除后索引不同步。

Revision ID: e5f6a7b8c9d0
Revises: d4e5f6a7b8c9
Create Date: 2026-11-29
"""

from typing import Sequence, Union

from alembic import op

revision: str = "e5f6a7b8c9d0"
down_revision: Union[str, None] = "d4e5f6a7b8c9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS chunks_ai")
    op.execute("DROP TRIGGER IF EXISTS chunks_ad")
    op.execute("DROP TRIGGER IF EXISTS chunks_au")

    op.execute(
        """
        CREATE TRIGGER chunks_ai AFTER INSERT ON chunks BEGIN
            INSERT INTO chunks_fts(rowid, chunk_id, text) VALUES (new.rowid, new.id, new.text);
        END
        """
    )
    op.execute(
        """
        CREATE TRIGGER chunks_ad AFTER DELETE ON chunks BEGIN
            DELETE FROM chunks_fts WHERE rowid = old.rowid;
        END
        """
    )
    op.execute(
        """
        CREATE TRIGGER chunks_au AFTER UPDATE ON chunks BEGIN
            DELETE FROM chunks_fts WHERE rowid = old.rowid;
            INSERT INTO chunks_fts(rowid, chunk_id, text) VALUES (new.rowid, new.id, new.text);
        END
        """
    )
    # 一次性重建，使既有行 rowid 与 chunks.rowid 对齐
    op.execute("DELETE FROM chunks_fts")
    op.execute("INSERT INTO chunks_fts(rowid, chunk_id, text) SELECT rowid, id, text FROM chunks")


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS chunks_ai")
    op.execute("DROP TRIGGER IF EXISTS chunks_ad")
    op.execute("DROP TRIGGER IF EXISTS chunks_au")
    op.execute(
        "CREATE TRIGGER chunks_ai AFTER INSERT ON chunks BEGIN "
        "INSERT INTO chunks_fts(chunk_id, text) VALUES (new.id, new.text); END"
    )
    op.execute(
        "CREATE TRIGGER chunks_ad AFTER DELETE ON chunks BEGIN "
        "INSERT INTO chunks_fts(chunks_fts, chunk_id, text) VALUES ('delete', old.id, old.text); END"
    )
    op.execute(
        "CREATE TRIGGER chunks_au AFTER UPDATE ON chunks BEGIN "
        "INSERT INTO chunks_fts(chunks_fts, chunk_id, text) VALUES ('delete', old.id, old.text); "
        "INSERT INTO chunks_fts(chunk_id, text) VALUES (new.id, new.text); END"
    )
