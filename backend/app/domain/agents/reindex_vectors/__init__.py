"""P8 子包导出：reindex_vectors（代码与配置均在本包内）。"""

from __future__ import annotations

from app.domain.agents.reindex_vectors.agent import (
    MANIFEST,
    SPEC,
    ReindexVectorsAgent,
    ReindexVectorsInput,
    ReindexVectorsOutput,
    create_agent,
)

__all__ = [
    "MANIFEST",
    "SPEC",
    "ReindexVectorsAgent",
    "ReindexVectorsInput",
    "ReindexVectorsOutput",
    "create_agent",
]
