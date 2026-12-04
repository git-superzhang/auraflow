"""FTS5 中文检索修复：索引改存分词文本，移除同步触发器

此前 `chunks_fts` 直接索引原文，而 FTS5 默认 unicode61 tokenizer 会把整段连续
汉字视为**一个** token（"今天北京天气" 无法用 "天气" 命中），同时 `_fts_query`
按单字拆 OR 也永远匹配不上，导致知识库关键词分支对中文实际为空。

修复方式：写入 `chunks_fts.text` 前先做字符 bigram 分词（与搜索管线 BM25 共用
`app/infra/tokenize.py` 的规则），由 repo 层显式同步；触发器因无法在 SQL 内分词
而移除。本迁移按同一规则重建既有索引。

Revision ID: b7c8d9e0f1a2
Revises: f6a7b8c9d0e1
Create Date: 2026-11-30
"""

from collections.abc import Sequence
from typing import Union

from alembic import op
from sqlalchemy import text

revision: str = "b7c8d9e0f1a2"
down_revision: Union[str, None] = "f6a7b8c9d0e1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_CJK_START = "\u4e00"
_CJK_END = "\u9fff"


def _tokenize(raw: str) -> list[str]:
    """迁移内联的分词实现（与 app/infra/tokenize.py 规则一致，避免耦合应用代码）。"""
    tokens: list[str] = []
    buf: list[str] = []
    in_cjk = False

    def flush() -> None:
        nonlocal buf
        if not buf:
            return
        if in_cjk:
            if len(buf) == 1:
                tokens.append(buf[0])
            else:
                tokens.extend(buf[i] + buf[i + 1] for i in range(len(buf) - 1))
        else:
            tokens.append("".join(buf))
        buf = []

    for ch in raw:
        if _CJK_START <= ch <= _CJK_END:
            if buf and not in_cjk:
                flush()
            in_cjk = True
            buf.append(ch)
        elif ch.isascii() and (ch.isalnum() or ch == "_"):
            if buf and in_cjk:
                flush()
            in_cjk = False
            buf.append(ch.lower())
        else:
            flush()
    flush()
    return tokens


def upgrade() -> None:
    for name in ("chunks_ai", "chunks_ad", "chunks_au"):
        op.execute(f"DROP TRIGGER IF EXISTS {name}")

    conn = op.get_bind()
    rows = conn.execute(text("SELECT id, text FROM chunks")).fetchall()
    op.execute("DELETE FROM chunks_fts")
    if rows:
        conn.execute(
            text("INSERT INTO chunks_fts(chunk_id, text) VALUES (:chunk_id, :text)"),
            [{"chunk_id": row[0], "text": " ".join(_tokenize(row[1] or ""))} for row in rows],
        )


def downgrade() -> None:
    op.execute("DELETE FROM chunks_fts")
    op.execute(
        "INSERT INTO chunks_fts(rowid, chunk_id, text) SELECT rowid, id, text FROM chunks"
    )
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
