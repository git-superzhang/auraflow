"""ArtifactStore：执行产物存储（P7 §6.6.2）。

协议定义见 domain/agents/base.py；本实现把文件写到 data/artifacts/。
"""

from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path
from typing import Any

from app.db.base import utcnow_iso
from app.domain.agents.base import ArtifactRef

from app.db import repo


class FileArtifactStore:
    """文件型产物存储。

    流程：save 写文件 + 落 artifacts 表；list 读表；load 读文件。
    """

    def __init__(self, root_dir: Path | None = None) -> None:
        self.root = root_dir or Path("data/artifacts")
        self.root.mkdir(parents=True, exist_ok=True)

    async def save(
        self, run_id: str, kind: str, content: bytes | str, meta: dict[str, Any]
    ) -> ArtifactRef:
        if isinstance(content, str):
            content_bytes = content.encode("utf-8")
        else:
            content_bytes = content
        content_hash = hashlib.sha256(content_bytes).hexdigest()

        # 子目录：run_id 前 2 位 / run_id
        subdir = self.root / run_id[:2] / run_id
        subdir.mkdir(parents=True, exist_ok=True)
        filename = f"{kind}_{uuid.uuid4().hex[:8]}.bin"
        path = subdir / filename
        path.write_bytes(content_bytes)

        # 落表
        artifact_id = uuid.uuid4().hex
        import sqlalchemy as sa
        from app.db.session import get_session_factory

        async with get_session_factory()() as session:
            await session.execute(
                sa.text(
                    "INSERT INTO artifacts (id, run_id, kind, content_hash, storage_path, meta, created_at)"
                    " VALUES (:id, :run_id, :kind, :content_hash, :storage_path, :meta, :created_at)"
                ),
                {
                    "id": artifact_id,
                    "run_id": run_id,
                    "kind": kind,
                    "content_hash": content_hash,
                    "storage_path": str(path),
                    "meta": json.dumps(meta, ensure_ascii=False),
                    "created_at": utcnow_iso(),
                },
            )
            await session.commit()

        return ArtifactRef(
            artifact_id=artifact_id,
            kind=kind,
            content_hash=content_hash,
            storage_path=str(path),
        )

    async def load(self, artifact_id: str) -> bytes:
        import sqlalchemy as sa
        from app.db.session import get_session_factory

        async with get_session_factory()() as session:
            row = (
                await session.execute(
                    sa.text("SELECT storage_path FROM artifacts WHERE id = :id"),
                    {"id": artifact_id},
                )
            ).fetchone()
        if row is None:
            raise FileNotFoundError(f"Artifact not found: {artifact_id}")
        path = Path(row[0])
        return path.read_bytes()

    async def list(self, run_id: str) -> list[ArtifactRef]:
        import sqlalchemy as sa
        from app.db.session import get_session_factory

        async with get_session_factory()() as session:
            rows = (
                await session.execute(
                    sa.text(
                        "SELECT id, kind, content_hash, storage_path FROM artifacts"
                        " WHERE run_id = :run_id ORDER BY created_at ASC"
                    ),
                    {"run_id": run_id},
                )
            ).fetchall()
        return [
            ArtifactRef(
                artifact_id=r[0],
                kind=r[1],
                content_hash=r[2],
                storage_path=r[3],
            )
            for r in rows
        ]
