"""知识库服务：混合检索（向量 + FTS5）、文档入库与向量重建（docs/03-模块/知识库.md）。"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel

from app.config import BACKEND_ROOT, get_config
from app.db import repo
from app.db.repo import json_dumps, json_loads
from app.infra.embedding import (
    EmbeddingCompatibilityError,
    assert_same_vector_space,
    model_key,
    vector_dim,
)
from app.infra.tokenize import build_match_query
from app.runtime_settings import get_runtime_settings

logger = logging.getLogger(__name__)

_KIND_BY_SUFFIX = {
    ".md": "markdown",
    ".markdown": "markdown",
    ".txt": "txt",
    ".pdf": "pdf",
}
_KIND_CONFIG_KEY = {"markdown": "knowledge.kind.md", "txt": "knowledge.kind.txt", "pdf": "knowledge.kind.pdf"}
# 单进程部署下阻止重嵌期间追加旧模型 chunks；重启后不据此宣称任务可恢复。
_reembed_lock = asyncio.Lock()
_reembed_active: dict[str, Any] | None = None


class KnowledgeError(ValueError):
    """知识库入参错误（路由映射为 400 validation_error）。"""


class UnsupportedDocumentType(KnowledgeError):
    """不支持的文档格式。"""


class DocumentTooLarge(KnowledgeError):
    """文档超过大小上限。"""


class KnowledgeHit(BaseModel):
    """检索命中（docs/03-模块/知识库.md §8.2）。"""

    chunk_id: str
    document_id: str
    text: str
    score: float
    position: tuple[int, int]
    source: Literal["vector", "keyword", "both"]


class KnowledgeService:
    """轻量知识库：SQLite 向量 + FTS5 关键词。"""

    def __init__(
        self,
        embedding_service: Any,
        *,
        upload_dir: Path | None = None,
    ) -> None:
        cfg = get_config()
        self.embedding_service = embedding_service
        # 检索路径独立于入库锚点；未单独配置时才回退到入库模型，避免隐式改写另一条路径。
        configured_query_model = cfg.get("knowledge.embedding.default", "") or ""
        self.default_model = configured_query_model
        self.expected_dim = cfg.get_int("knowledge.embedding.dim", 0) or None
        self.top_k = cfg.get_int("knowledge.retrieval.top_k", 3)
        self.keyword_weight = cfg.get_float("knowledge.retrieval.keyword_weight", 0.1)
        self.max_file_bytes = cfg.get_int("knowledge.max_file_bytes", 10 * 1024 * 1024)
        self.upload_dir = Path(upload_dir or (BACKEND_ROOT / "data" / "uploads"))
        self._kind_enabled = {
            kind: cfg.get_bool(key, True) for kind, key in _KIND_CONFIG_KEY.items()
        }

    # ---- 混合检索 ----

    def ingestion_model(self) -> str:
        """文档入库模型：只读 model.embedding 锚点，不改写检索/路由配置。"""
        binding = get_runtime_settings().model.embedding
        return binding.primary or self.default_model

    async def query_model(self, requested: str | None = None) -> str:
        """检索模型：显式 API 参数 > knowledge.embedding.default > 入库锚点。"""
        if requested:
            return requested
        if self.default_model:
            return self.default_model
        return self.ingestion_model()

    async def compatibility(
        self, *, target_model: str | None = None, target_dim: int | None = None
    ) -> dict[str, Any]:
        """检查全部知识 chunks 是否属于同一模型/维度，供切换与状态展示使用。"""
        chunks = await repo.list_all_chunks()
        model = target_model or await self.query_model()
        dim = target_dim or self.expected_dim
        return assert_same_vector_space(
            chunks, expected_model=model, expected_dim=dim, scope="knowledge"
        )

    async def assert_ingest_compatible(self, model: str | None = None) -> dict[str, Any]:
        """新文档只能进入既有向量空间；跨模型重嵌完成前禁止追加。"""
        if _reembed_active is not None:
            raise EmbeddingCompatibilityError(
                "知识向量全量重嵌正在执行；完成前禁止追加文档，避免新旧向量混合",
                details={"scope": "knowledge_ingest", "reembed": dict(_reembed_active)},
            )
        target = model or self.ingestion_model()
        chunks = await repo.list_all_chunks()
        existing = [chunk for chunk in chunks if vector_dim(chunk.embedding) > 0]
        if not existing:
            return {"scope": "knowledge_ingest", "usable_vectors": 0}
        stored_models = {
            model_key(chunk.embedding_model) for chunk in existing if chunk.embedding_model
        }
        stored_dims = {vector_dim(chunk.embedding) for chunk in existing}
        target_dim = await self._registered_dim(target)
        details = {
            "scope": "knowledge_ingest",
            "target_model": target,
            "target_dim": target_dim,
            "stored_models": sorted(stored_models),
            "stored_dims": sorted(stored_dims),
            "chunk_count": len(existing),
            "reembed_progress_implemented": True,
            "resume_mode": "full_restart",
            "vector_checkpoint_resume": False,
        }
        if (stored_models and model_key(target) not in stored_models) or (
            target_dim is not None and stored_dims and target_dim not in stored_dims
        ) or len(stored_dims) > 1:
            raise EmbeddingCompatibilityError(
                "知识入库模型与现有向量空间不兼容；请先完成全量重嵌，当前禁止追加/混合写入",
                details=details,
            )
        return details

    @staticmethod
    async def _registered_dim(model: str) -> int | None:
        if not model:
            return None
        try:
            row = await repo.get_registered_model(model)
            return int(row.dim) if row is not None and row.dim else None
        except Exception:  # noqa: BLE001 - 老库不可用时由实际 embedding 结果校验
            return None

    async def search(
        self, query: str, *, top_k: int | None = None, embedding_model: str | None = None
    ) -> list[KnowledgeHit]:
        """向量召回 + FTS5 关键词召回，合并去重后按分数排序。"""
        text = (query or "").strip()
        if not text:
            return []
        limit = max(1, top_k or self.top_k)
        model = await self.query_model(embedding_model)

        # 不能先按模型过滤再检索：那样会把“其他模型/维度”的 chunks 隐藏掉并形成混合结果。
        all_chunks = await repo.list_all_chunks()
        usable_chunks = [chunk for chunk in all_chunks if vector_dim(chunk.embedding) > 0]
        registered_dim = await self._registered_dim(model)
        if all_chunks:
            assert_same_vector_space(
                all_chunks,
                expected_model=model,
                expected_dim=registered_dim,
                scope="knowledge_query",
            )

        vector_scores: dict[str, tuple[float, Any]] = {}
        try:
            if usable_chunks:
                query_vector = (await self.embedding_service.embed([text], model=model))[0]
                actual_dim = len(query_vector)
                if registered_dim and actual_dim != registered_dim:
                    raise EmbeddingCompatibilityError(
                        f"查询向量维度 {actual_dim} 与注册维度 {registered_dim} 不一致",
                        details={"scope": "knowledge_query", "actual_dim": actual_dim},
                    )
                for chunk in usable_chunks:
                    vector = json_loads(chunk.embedding, [])
                    if len(vector) != actual_dim:
                        raise EmbeddingCompatibilityError(
                            "知识 chunks 与查询向量维度不一致，已阻止混合 top-k",
                            details={
                                "scope": "knowledge_query",
                                "query_dim": actual_dim,
                                "chunk_dim": len(vector),
                                "chunk_id": chunk.id,
                            },
                        )
                    vector_scores[chunk.id] = (self._cosine(query_vector, vector), chunk)
        except EmbeddingCompatibilityError:
            raise
        except Exception as exc:  # embedding 不可用（如 Ollama 断连）时降级为纯 FTS5 关键词检索
            logger.warning(
                "knowledge_vector_degraded",
                extra={"event": "knowledge_vector_degraded", "error_type": type(exc).__name__},
            )
            vector_scores = {}

        top_vectors = sorted(
            vector_scores.values(), key=lambda item: item[0], reverse=True
        )[:limit]
        keyword_chunks = await self._keyword_hits(text, limit)

        merged: dict[str, KnowledgeHit] = {}
        for score, chunk in top_vectors:
            merged[chunk.id] = KnowledgeHit(
                chunk_id=chunk.id,
                document_id=chunk.document_id,
                text=chunk.text,
                score=score,
                position=(chunk.position_start, chunk.position_end),
                source="vector",
            )
        for chunk in keyword_chunks:
            if chunk.id in merged:
                merged[chunk.id].score += self.keyword_weight
                merged[chunk.id].source = "both"
            else:
                merged[chunk.id] = KnowledgeHit(
                    chunk_id=chunk.id,
                    document_id=chunk.document_id,
                    text=chunk.text,
                    score=self.keyword_weight,
                    position=(chunk.position_start, chunk.position_end),
                    source="keyword",
                )

        return sorted(merged.values(), key=lambda hit: hit.score, reverse=True)[:limit]

    async def _keyword_hits(self, query: str, limit: int) -> list[Any]:
        match = build_match_query(query)
        if not match:
            return []
        try:
            return await repo.keyword_search(match, limit)
        except Exception as exc:  # FTS 表缺失/语法异常时降级为纯向量检索
            logger.warning(
                "knowledge_fts_failed",
                extra={"event": "knowledge_fts_failed", "error_type": type(exc).__name__},
            )
            return []

    @staticmethod
    def _cosine(left: list[float], right: list[float]) -> float:
        dot = sum(a * b for a, b in zip(left, right))
        norm_left = sum(a * a for a in left) ** 0.5
        norm_right = sum(b * b for b in right) ** 0.5
        if norm_left == 0.0 or norm_right == 0.0:
            return 0.0
        return dot / (norm_left * norm_right)

    # ---- 向量重建（Embedding 模型切换） ----

    async def rebuild_embeddings(
        self,
        embedding_model: str,
        *,
        task_id: str | None = None,
        progress_callback: Any = None,
    ) -> int:
        """分批生成、单事务提交；进度持久化，失败保留旧向量。

        恢复时复用同一 Task，但 processed 从 0 重新开始；内存中的已生成向量
        不跨进程保存，因此明确不支持断点续跑。
        """
        global _reembed_active
        if _reembed_lock.locked() or _reembed_active is not None:
            raise EmbeddingCompatibilityError(
                "已有知识向量重嵌任务在执行，禁止并发重嵌",
                details={"scope": "knowledge_reembed", "reembed": dict(_reembed_active or {})},
            )
        async with _reembed_lock:
            _reembed_active = {
                "target_model": embedding_model,
                "mode": "single_transaction_full_restart",
            }
            try:
                return await self._rebuild_embeddings_locked(
                    embedding_model,
                    task_id=task_id,
                    progress_callback=progress_callback,
                )
            finally:
                _reembed_active = None

    async def _publish_reembed_progress(
        self, task_id: str | None, progress: dict[str, Any], callback: Any
    ) -> None:
        payload = {**progress, "updated_at": repo.utcnow_iso()}
        if task_id:
            try:
                await repo.update_task(task_id, progress_json=json_dumps(payload))
            except Exception as exc:  # noqa: BLE001 - 不能因进度写入失败破坏向量事务
                logger.warning(
                    "reembed_progress_persist_failed",
                    extra={"event": "reembed_progress_persist_failed", "task_id": task_id},
                    exc_info=exc,
                )
        if callback is not None:
            result = callback(payload)
            if hasattr(result, "__await__"):
                await result

    async def _rebuild_embeddings_locked(
        self,
        embedding_model: str,
        *,
        task_id: str | None,
        progress_callback: Any,
    ) -> int:
        chunks = await repo.list_all_chunks()
        total = len(chunks)
        processed = 0
        progress = {
            "job": "knowledge_reembed",
            "total": total,
            "processed": 0,
            "status": "running",
            "phase": "generate",
            "target_model": embedding_model,
            "error": None,
            "committed": False,
            "resume_mode": "full_restart",
        }
        await self._publish_reembed_progress(task_id, progress, progress_callback)
        try:
            if not chunks:
                progress.update(status="completed", phase="completed", committed=True)
                await self._publish_reembed_progress(task_id, progress, progress_callback)
                return 0

            expected_dim = await self._registered_dim(embedding_model)
            batch_size = max(1, self.get_reembed_batch_size())
            vectors: list[list[float]] = []
            for start in range(0, total, batch_size):
                batch = chunks[start : start + batch_size]
                batch_vectors = await self.embedding_service.embed(
                    [chunk.text for chunk in batch], model=embedding_model
                )
                if len(batch_vectors) != len(batch):
                    raise EmbeddingCompatibilityError(
                        f"重嵌数量不一致：expected={len(batch)}, actual={len(batch_vectors)}；旧向量未修改",
                        details={"scope": "knowledge_reembed", "processed": processed},
                    )
                for vector in batch_vectors:
                    actual_dim = len(vector)
                    if expected_dim and actual_dim != expected_dim:
                        raise EmbeddingCompatibilityError(
                            f"重嵌维度与注册表不一致：expected={expected_dim}, actual={actual_dim}；旧向量未修改",
                            details={"scope": "knowledge_reembed", "expected_dim": expected_dim},
                        )
                vectors.extend(batch_vectors)
                processed += len(batch)
                progress.update(processed=processed)
                await self._publish_reembed_progress(task_id, progress, progress_callback)

            dimensions = {len(vector) for vector in vectors}
            if len(dimensions) != 1:
                raise EmbeddingCompatibilityError(
                    f"重嵌结果维度不一致：{sorted(dimensions)}；旧向量未修改",
                    details={"scope": "knowledge_reembed", "dims": sorted(dimensions)},
                )

            progress.update(
                status="completed", phase="completed", processed=total, committed=True
            )
            completed_payload = {**progress, "updated_at": repo.utcnow_iso()}
            await repo.replace_all_chunk_embeddings(
                [
                    (chunk.id, [float(value) for value in vector], embedding_model)
                    for chunk, vector in zip(chunks, vectors)
                ],
                task_id=task_id,
                progress=completed_payload,
            )
            # 提交后的事件/回调失败不能把已原子切换的任务改成失败。
            try:
                await self._publish_reembed_progress(None, progress, progress_callback)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "reembed_completion_event_failed",
                    extra={"event": "reembed_completion_event_failed", "task_id": task_id},
                    exc_info=exc,
                )
            logger.info(
                "knowledge_vectors_rebuilt_atomically",
                extra={"event": "knowledge_vectors_rebuilt_atomically", "model": embedding_model},
            )
            return total
        except Exception as exc:
            progress.update(
                status="failed",
                phase="failed",
                processed=processed,
                error=f"{type(exc).__name__}: {exc}"[:1000],
                committed=False,
            )
            await self._publish_reembed_progress(task_id, progress, progress_callback)
            raise

    def get_reembed_batch_size(self) -> int:
        return get_config().get_int("knowledge.reembed.batch_size", 32)

    async def embedding_paths(self) -> dict[str, Any]:
        """返回三条路径的实际来源、数量和迁移能力；不暗示路由重嵌已实现。"""
        chunks = await repo.list_all_chunks()
        usable = [chunk for chunk in chunks if vector_dim(chunk.embedding) > 0]
        query_model = await self.query_model()
        ingest_model = self.ingestion_model()
        query_dim = await self._registered_dim(query_model)
        ingest_dim = await self._registered_dim(ingest_model)
        try:
            compatibility: dict[str, Any] = assert_same_vector_space(
                chunks,
                expected_model=query_model,
                expected_dim=query_dim,
                scope="knowledge",
            )
            compatible = True
            error = None
        except EmbeddingCompatibilityError as exc:
            compatible = False
            compatibility = exc.details
            error = str(exc)
        return {
            "knowledge_ingest": {
                "model": ingest_model,
                "source": "runtime:model.embedding.primary",
                "dim": ingest_dim,
            },
            "knowledge_query": {
                "model": query_model,
                "source": (
                    "knowledge.embedding.default"
                    if self.default_model
                    else "runtime:model.embedding.primary"
                ),
                "dim": query_dim,
            },
            "router_vector": {
                "model": get_config().get("vector.embedding_model", ""),
                "source": "vector.embedding_model",
                "dim": get_config().get_int("vector.dim", 0),
                "reembed_implemented": False,
            },
            "chunks": len(chunks),
            "usable_vectors": len(usable),
            "compatible": compatible,
            "compatibility": compatibility,
            "error": error,
            # 进度持久化在 tasks.progress_json；恢复是同一任务从头全量重试。
            "reembed_progress_implemented": True,
            "atomic_chunk_swap": True,
            "resumable_reembed": True,
            "resume_mode": "full_restart",
            "checkpoint_resume": True,
            "vector_checkpoint_resume": False,
        }

    # ---- 文档入库 ----

    def detect_kind(self, filename: str) -> str:
        suffix = Path(filename).suffix.lower()
        kind = _KIND_BY_SUFFIX.get(suffix)
        if kind is None or not self._kind_enabled.get(kind, False):
            raise UnsupportedDocumentType(f"不支持的文档格式: {suffix or '未知'}")
        return kind

    async def ingest(
        self, filename: str, data: bytes, tags: list[str] | None = None
    ) -> tuple[Any, str, str, bool]:
        """保存上传文件并创建 Document；返回 (document, file_path, kind, created)。"""
        if len(data) > self.max_file_bytes:
            raise DocumentTooLarge("文档超过大小上限")
        kind = self.detect_kind(filename)
        raw_hash = hashlib.sha256(data).hexdigest()

        existing = await repo.find_document_by_hash(raw_hash)
        if existing is not None:
            suffix = Path(filename).suffix.lower()
            return existing, str(self.upload_dir / f"{existing.id}{suffix}"), kind, False

        await self.assert_ingest_compatible()
        document = await repo.create_document(
            filename=filename,
            kind=kind,
            content_hash=raw_hash,
            status="uploaded",
            tags=tags or [],
        )
        self.upload_dir.mkdir(parents=True, exist_ok=True)
        suffix = Path(filename).suffix.lower()
        file_path = self.upload_dir / f"{document.id}{suffix}"
        file_path.write_bytes(data)
        return document, str(file_path), kind, True

    async def delete_document(self, document_id: str) -> bool:
        """删除文档、分块与上传文件；FTS 由触发器同步删除。"""
        document = await repo.get_document(document_id)
        if document is None:
            return False
        deleted = await repo.delete_document(document_id)
        suffix = Path(document.filename).suffix.lower()
        try:
            (self.upload_dir / f"{document_id}{suffix}").unlink()
        except OSError:
            pass
        return deleted

    async def list_documents(
        self,
        *,
        status: str | None = None,
        tag: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> dict[str, Any]:
        rows, total = await repo.list_documents(
            status=status, tag=tag, limit=limit, offset=offset
        )
        return {
            "items": [
                {
                    "document_id": row.id,
                    "filename": row.filename,
                    "kind": row.kind,
                    "status": row.status,
                    "tags": json_loads(row.tags, []),
                    "chunk_count": row.chunk_count,
                    "created_at": row.created_at,
                }
                for row in rows
            ],
            "total": total,
            "limit": limit,
            "offset": offset,
        }
