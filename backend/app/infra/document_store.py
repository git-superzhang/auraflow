"""文档存储实现（Agent 通过 DocumentStore 抽象访问，不直连 DB）。"""

from __future__ import annotations

from typing import Any

from app.db import repo
from app.infra.embedding import EmbeddingCompatibilityError, model_key, vector_dim


class DbDocumentStore:
    """基于 SQLite 的文档/分块存储。"""

    async def get_document(self, document_id: str) -> Any:
        return await repo.get_document(document_id)

    async def update_document(self, document_id: str, **fields: Any) -> None:
        await repo.update_document(document_id, **fields)

    async def find_by_hash(self, content_hash: str) -> Any:
        return await repo.find_document_by_hash(content_hash)

    async def replace_chunks(
        self,
        document_id: str,
        chunks: list[Any],
        vectors: list[list[float]],
        embedding_model: str,
    ) -> int:
        """同文档覆盖可替换自身旧向量；与全量重嵌互斥，禁止混合新旧空间。"""
        from app.services.knowledge import _reembed_lock

        if _reembed_lock.locked():
            raise EmbeddingCompatibilityError(
                "知识向量全量重嵌正在执行；完成前禁止写入文档 chunks",
                details={"scope": "knowledge_ingest", "action": "wait_for_reembed"},
            )
        async with _reembed_lock:
            existing = [
                chunk for chunk in await repo.list_all_chunks()
                if chunk.document_id != document_id and vector_dim(chunk.embedding) > 0
            ]
            if existing:
                stored_models = {
                    model_key(chunk.embedding_model)
                    for chunk in existing if chunk.embedding_model
                }
                stored_dims = {vector_dim(chunk.embedding) for chunk in existing}
                new_dims = {len(vector) for vector in vectors}
                incompatible = (
                    (stored_models and model_key(embedding_model) not in stored_models)
                    or (new_dims and stored_dims and not (new_dims <= stored_dims))
                    or len(stored_dims) > 1
                    or len(new_dims) > 1
                )
                if incompatible:
                    raise EmbeddingCompatibilityError(
                        "禁止将新模型/维度的文档 chunks 写入既有知识向量空间；请先完成全量重嵌",
                        details={
                            "scope": "knowledge_ingest",
                            "target_model": embedding_model,
                            "target_dims": sorted(new_dims),
                            "stored_models": sorted(stored_models),
                            "stored_dims": sorted(stored_dims),
                            "action": "complete_reembed_first",
                        },
                    )
            return await repo.replace_document_chunks(
                document_id, chunks, vectors, embedding_model
            )
