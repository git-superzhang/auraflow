"""M6 验收：文档解析状态机/去重/分块落库、混合检索、向量重建。"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from app.config import get_config
from app.db import repo
from app.domain.agents.base import AgentDeps, RunContext
from app.domain.agents.document import DocumentAgent, DocumentInput, TagOutput
from app.domain.pipeline.chunk import Chunk
from app.infra.document_store import DbDocumentStore
from app.infra.embedding import EmbeddingCompatibilityError
from app.infra.model_types import ModelOutput
from app.services.knowledge import KnowledgeService


def run(coro: Any) -> Any:
    return asyncio.run(coro)


class FakeGateway:
    def __init__(self, summary: str = "这是摘要") -> None:
        self.summary = summary
        self.unloaded: list[str] = []

    async def complete(self, profile: str, messages: Sequence[Any], **kwargs: Any) -> ModelOutput:
        return ModelOutput(text=self.summary, prompt_tokens=1, completion_tokens=1, model=profile)

    async def complete_json(
        self, profile: str, messages: Sequence[Any], schema: type, **kwargs: Any
    ) -> Any:
        return TagOutput(tags=["技术", "测试"])

    async def stream(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("文档 Agent 不使用流式")

    async def ensure_loaded(self, profile: str) -> None:
        return None

    async def unload(self, profile: str) -> None:
        self.unloaded.append(profile)

    def token_stats(self) -> dict[str, int]:
        return {"prompt": 0, "completion": 0, "total": 0}


class FakeEmbed:
    def __init__(self, vector: list[float] | None = None) -> None:
        self.vector = vector or [1.0, 0.0]
        self.models: list[str | None] = []

    async def embed(self, texts: list[str], *, model: str | None = None) -> list[list[float]]:
        self.models.append(model)
        return [list(self.vector) for _ in texts]


async def _new_document(name: str = "spec.md", tags: list[str] | None = None) -> Any:
    return await repo.create_document(
        filename=name,
        kind="markdown",
        content_hash=repo.new_id(),
        status="uploaded",
        tags=tags or [],
    )


def test_document_agent_parses_dedupes_and_persists(temp_db: None, tmp_path: Path) -> None:
    async def scenario() -> None:
        cfg = get_config()
        assert cfg.get_int("knowledge.chunk.size") == 500

        file_path = tmp_path / "spec.md"
        file_path.write_text(
            "# 标题\n\nAuraFlow 知识库测试文档。keep_alive 是模型驻留策略，"
            "vectorstore 使用 SQLite 存储。",
            encoding="utf-8",
        )
        gateway = FakeGateway()
        embed = FakeEmbed()
        agent = DocumentAgent(
            AgentDeps(
                model_gateway=gateway,
                embedding_service=embed,
                document_store=DbDocumentStore(),
            )
        )
        document = await _new_document(tags=["用户标签"])
        payload = await agent.validate_input(
            {
                "document_id": document.id,
                "file_path": str(file_path),
                "kind": "markdown",
                "filename": "spec.md",
                "tags": ["用户标签"],
            }
        )
        output = await agent.run(payload, RunContext("run-doc-1"))

        assert output.status == "ready"
        assert output.chunk_count >= 1
        stored = await repo.get_document(document.id)
        assert stored.status == "ready"
        assert stored.summary == "这是摘要"
        assert "用户标签" in stored.tags and "技术" in stored.tags
        assert stored.chunk_count == output.chunk_count
        chunks = await repo.list_chunks_for_model("bge-base-zh")
        assert len(chunks) == output.chunk_count
        assert chunks[0].position_end > chunks[0].position_start
        assert gateway.unloaded == ["bge-base-zh"]

        # 相同纯文本再次解析 → 去重，不重复分块
        duplicate_doc = await _new_document(name="copy.md")
        duplicate_payload = await agent.validate_input(
            {
                "document_id": duplicate_doc.id,
                "file_path": str(file_path),
                "kind": "markdown",
                "filename": "copy.md",
                "tags": [],
            }
        )
        duplicate_output = await agent.run(duplicate_payload, RunContext("run-doc-2"))
        assert duplicate_output.duplicate is True
        assert duplicate_output.chunk_count == output.chunk_count
        assert (await repo.get_document(duplicate_doc.id)).status == "ready"
        assert len(await repo.list_all_chunks()) == len(chunks)

    run(scenario())


def test_document_agent_marks_failed_on_bad_file(temp_db: None, tmp_path: Path) -> None:
    async def scenario() -> None:
        agent = DocumentAgent(
            AgentDeps(
                model_gateway=FakeGateway(),
                embedding_service=FakeEmbed(),
                document_store=DbDocumentStore(),
            )
        )
        document = await _new_document()
        payload = DocumentInput(
            document_id=document.id,
            file_path=str(tmp_path / "missing.md"),
            kind="markdown",
        )
        output = await agent.run(payload, RunContext("run-doc-fail"))
        assert output.status == "failed"
        assert (await repo.get_document(document.id)).status == "failed"

    run(scenario())


async def _seed_chunks() -> tuple[str, str]:
    doc_a = await repo.create_document(
        filename="a.md", kind="markdown", content_hash=repo.new_id(), status="ready"
    )
    doc_b = await repo.create_document(
        filename="b.md", kind="markdown", content_hash=repo.new_id(), status="ready"
    )
    chunk_a = Chunk(
        chunk_id=repo.new_id(),
        source_id=0,
        text="AuraFlow vectorstore 实现细节说明",
        position=(0, 20),
        token_count=20,
    )
    chunk_b = Chunk(
        chunk_id=repo.new_id(),
        source_id=0,
        text="uniqueterm 另一个主题的内容",
        position=(30, 50),
        token_count=20,
    )
    await repo.replace_document_chunks(doc_a.id, [chunk_a], [[1.0, 0.0]], "bge-base-zh")
    await repo.replace_document_chunks(doc_b.id, [chunk_b], [[0.0, 1.0]], "bge-base-zh")
    return doc_a.id, doc_b.id


def test_knowledge_hybrid_search_merges_vector_and_keyword(temp_db: None) -> None:
    async def scenario() -> None:
        doc_a, doc_b = await _seed_chunks()
        service = KnowledgeService(FakeEmbed([1.0, 0.0]))

        both = await service.search("vectorstore", top_k=3)
        assert both[0].document_id == doc_a
        assert both[0].source == "both"
        assert both[0].score > 1.0  # 向量 1.0 + 关键词 0.1

        keyword_only = await service.search("uniqueterm", top_k=3)
        assert len(keyword_only) == 2
        assert keyword_only[0].document_id == doc_a  # 向量主排序在前
        assert keyword_only[0].source == "vector"
        hit_b = next(hit for hit in keyword_only if hit.document_id == doc_b)
        assert hit_b.source == "both"
        assert hit_b.score == 0.1  # 向量 0 + 关键词 0.1
        assert hit_b.position == (30, 50)

    run(scenario())


def test_knowledge_keyword_branch_hits_chinese(temp_db: None) -> None:
    """中文按 bigram 分词入库后关键词分支可命中（修复前 FTS5 对中文 0 命中）。"""

    async def scenario() -> None:
        _, doc_b = await _seed_chunks()
        service = KnowledgeService(FakeEmbed([1.0, 0.0]))

        hits = await service.search("另一个主题", top_k=3)
        hit = next(item for item in hits if item.document_id == doc_b)
        assert hit.source == "both"
        assert hit.score == 0.1
        assert hit.position == (30, 50)

    run(scenario())


def test_knowledge_rebuild_embeddings_switches_model(temp_db: None) -> None:
    async def scenario() -> None:
        await _seed_chunks()
        embed = FakeEmbed([1.0, 0.0])
        service = KnowledgeService(embed)

        switched = await service.rebuild_embeddings("snowflake-arctic-embed")
        assert switched == 2
        assert embed.models[-1] == "snowflake-arctic-embed"

        for chunk in await repo.list_all_chunks():
            assert chunk.embedding_model == "snowflake-arctic-embed"

        # 旧模型检索必须显式冲突，不能假装“没有向量”或只查关键词形成降级结果。
        try:
            await service.search("zzz", embedding_model="bge-base-zh")
        except EmbeddingCompatibilityError:
            pass
        else:
            raise AssertionError("旧模型检索应被阻止")
        hits = await service.search(
            "uniqueterm", embedding_model="snowflake-arctic-embed"
        )
        assert hits


def test_knowledge_reembed_failure_keeps_old_vectors(temp_db: None) -> None:
    class FailOnceEmbed(FakeEmbed):
        async def embed(self, texts: list[str], *, model: str | None = None):
            if model == "broken-model":
                raise RuntimeError("provider unavailable")
            return await super().embed(texts, model=model)

    async def scenario() -> None:
        await _seed_chunks()
        service = KnowledgeService(FailOnceEmbed([1.0, 0.0]))
        try:
            await service.rebuild_embeddings("broken-model")
        except RuntimeError:
            pass
        else:
            raise AssertionError("重嵌失败应向上传播")
        chunks = await repo.list_all_chunks()
        assert len(chunks) == 2
        assert {chunk.embedding_model for chunk in chunks} == {"bge-base-zh"}
        assert {chunk.embedding for chunk in chunks} == {"[1.0, 0.0]", "[0.0, 1.0]"}


def test_reembed_progress_persists_failure_and_same_task_full_retry(temp_db: None) -> None:
    calls = 0

    class FlakyBatchEmbed(FakeEmbed):
        async def embed(self, texts: list[str], *, model: str | None = None):
            nonlocal calls
            calls += 1
            if model == "target-model" and calls == 2:
                raise RuntimeError("batch provider failed")
            return [([1.0, 0.0] if model == "target-model" else [0.0, 1.0]) for _ in texts]

    async def scenario() -> None:
        await _seed_chunks()
        task = await repo.create_task(
            idempotency_key=repo.new_id(),
            task_type="reindex_vectors",
            agent_id="reindex_vectors",
            input_data={"model": "target-model"},
            timeout_s=60,
        )
        run_row = await repo.create_run(
            task_id=task.id,
            agent_id="reindex_vectors",
            agent_version="test",
            model_profile=None,
            input_data={"model": "target-model"},
            timeout_s=60,
        )
        await repo.save_checkpoint(
            run_row.id,
            "reembed_started",
            {"target_model": "target-model", "resume_mode": "full_restart"},
        )
        cfg = get_config()
        old_batch_size = cfg.get("knowledge.reembed.batch_size")
        cfg.set_override("knowledge.reembed.batch_size", "1")
        progress_events: list[dict[str, Any]] = []
        service = KnowledgeService(FlakyBatchEmbed())
        try:
            try:
                await service.rebuild_embeddings(
                    "target-model",
                    task_id=task.id,
                    progress_callback=progress_events.append,
                )
            except RuntimeError:
                pass
            else:
                raise AssertionError("第二批失败应向上传播")

            failed = await repo.get_task(task.id)
            progress = repo.json_loads(failed.progress_json, {})
            assert progress["job"] == "knowledge_reembed"
            assert progress["total"] == 2
            assert progress["processed"] == 1
            assert progress["status"] == "failed"
            assert progress["target_model"] == "target-model"
            assert "batch provider failed" in progress["error"]
            assert progress["committed"] is False
            assert progress_events[-1]["status"] == "failed"

            # 旧模型/向量没有被覆盖，仍可完成旧空间检索。
            old_chunks = await repo.list_all_chunks()
            assert {chunk.embedding_model for chunk in old_chunks} == {"bge-base-zh"}
            hits = await service.search("uniqueterm", embedding_model="bge-base-zh")
            assert hits

            # 同一 Task 的现有恢复入口创建新 Run；恢复语义为从头全量执行。
            from app.domain.runtime.task_queue import TaskQueue
            from app.domain.runtime.scheduler import Scheduler
            from app.services.task import TaskService

            await repo.update_task(task.id, status="failed", finished_at=repo.utcnow_iso())
            await repo.update_run(run_row.id, status="failed", finished_at=repo.utcnow_iso())
            resume_service = TaskService(
                queue=TaskQueue(), scheduler=Scheduler(), registry=None, worker=None  # type: ignore[arg-type]
            )
            resumed = await resume_service.resume_run(task.id, run_row.id)
            assert resumed["status"] == "created"
            assert resumed["run_id"] != run_row.id
            assert len(await repo.list_runs_for_task(task.id)) == 2

            # 同一任务/输入重新执行：明确从 0 全量重试，而非第二批断点续跑。
            calls = 10
            switched = await service.rebuild_embeddings("target-model", task_id=task.id)
            assert switched == 2
            completed = repo.json_loads((await repo.get_task(task.id)).progress_json, {})
            assert completed["status"] == "completed"
            assert completed["processed"] == 2
            assert completed["committed"] is True
            assert completed["resume_mode"] == "full_restart"
            assert {chunk.embedding_model for chunk in await repo.list_all_chunks()} == {
                "target-model"
            }
        finally:
            if old_batch_size is None:
                cfg.clear_override("knowledge.reembed.batch_size")
            else:
                cfg.set_override("knowledge.reembed.batch_size", old_batch_size)

    run(scenario())


def test_chunk_swap_rolls_back_all_rows_on_missing_chunk(temp_db: None) -> None:
    async def scenario() -> None:
        await _seed_chunks()
        chunks = await repo.list_all_chunks()
        before = {
            chunk.id: (chunk.embedding, chunk.embedding_model) for chunk in chunks
        }
        updates = [
            (chunks[0].id, [9.0, 9.0], "target-model"),
            ("missing-chunk-id", [8.0, 8.0], "target-model"),
        ]
        try:
            await repo.replace_all_chunk_embeddings(updates)
        except KeyError:
            pass
        else:
            raise AssertionError("缺失 chunk 应导致事务失败")
        after = {chunk.id: chunk for chunk in await repo.list_all_chunks()}
        for chunk_id, original in before.items():
            assert (after[chunk_id].embedding, after[chunk_id].embedding_model) == original

    run(scenario())


def test_reembed_progress_survives_engine_reopen(temp_db: None) -> None:
    async def scenario() -> None:
        from app.db.session import dispose_engine

        task = await repo.create_task(
            idempotency_key=repo.new_id(),
            task_type="reindex_vectors",
            agent_id="reindex_vectors",
            input_data={},
            timeout_s=60,
        )
        await repo.update_task(
            task.id,
            progress_json=repo.json_dumps({
                "job": "knowledge_reembed",
                "total": 7,
                "processed": 3,
                "status": "failed",
                "target_model": "persisted-model",
                "error": "restart safe",
            }),
        )
        await dispose_engine()
        reopened = await repo.get_task(task.id)
        progress = repo.json_loads(reopened.progress_json, {})
        assert progress["processed"] == 3
        assert progress["total"] == 7
        assert progress["target_model"] == "persisted-model"
        assert progress["error"] == "restart safe"

    run(scenario())


def test_reembed_checkpoint_enables_same_task_resume(temp_db: None) -> None:
    async def scenario() -> None:
        from app.domain.agents.base import AgentDeps, RunContext
        from app.domain.agents.reindex_vectors.agent import (
            ReindexVectorsAgent,
            ReindexVectorsInput,
        )
        from app.infra.checkpoint_store import DbCheckpointStore

        await _seed_chunks()
        task = await repo.create_task(
            idempotency_key=repo.new_id(),
            task_type="reindex_vectors",
            agent_id="reindex_vectors",
            input_data={"model": "target-model"},
            timeout_s=60,
        )
        run_row = await repo.create_run(
            task_id=task.id,
            agent_id="reindex_vectors",
            agent_version="test",
            model_profile=None,
            input_data={"model": "target-model"},
            timeout_s=60,
        )
        agent = ReindexVectorsAgent(AgentDeps(model_gateway=FakeGateway(), embedding_service=FakeEmbed()))  # type: ignore[arg-type]
        ctx = RunContext(run_row.id, task.id, checkpoint_store=DbCheckpointStore())
        output = await agent.run(ReindexVectorsInput(model="target-model"), ctx)
        assert output.done == 2
        checkpoint = await repo.load_checkpoint(run_row.id)
        assert checkpoint is not None
        assert checkpoint["resume_mode"] == "full_restart"
        assert checkpoint["committed"] is True

    run(scenario())


def test_embedding_paths_are_independent_and_progress_is_honest(temp_db: None) -> None:
    async def scenario() -> None:
        service = KnowledgeService(FakeEmbed())
        paths = await service.embedding_paths()
        assert paths["knowledge_ingest"]["source"] == "runtime:model.embedding.primary"
        assert paths["knowledge_query"]["source"] == "knowledge.embedding.default"
        assert paths["router_vector"]["source"] == "vector.embedding_model"
        assert paths["knowledge_ingest"]["model"] != paths["router_vector"]["model"]
        assert paths["reembed_progress_implemented"] is True
        assert paths["resumable_reembed"] is True
        assert paths["resume_mode"] == "full_restart"
        assert paths["vector_checkpoint_resume"] is False
        assert paths["router_vector"]["reembed_implemented"] is False

    run(scenario())
