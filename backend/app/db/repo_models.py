"""文档/模型注册中心/调用日志仓储函数。

从 repo.py 拆出，保持函数签名和行为完全一致。
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import Select, case, delete, exists, func, select, text, update

from app.db.base import utcnow_iso
from app.db.models import (
    AppSetting,
    Chunk,
    Document,
    ModelCallLog,
    ModelProvider,
    ModelRegistry,
    Task,
)
from app.db.repo_utils import json_dumps, json_loads, new_id
from app.db.session import get_session_factory
from app.infra.gateway.context import CallRecord, CallSource
from app.infra.tokenize import tokenized_text

# ---- Document / Chunk ----


async def create_document(
    *,
    filename: str,
    kind: str,
    content_hash: str,
    status: str = "uploaded",
    tags: list[str] | None = None,
    summary: str = "",
    chunk_count: int = 0,
) -> Document:
    now = utcnow_iso()
    row = Document(
        id=new_id(),
        filename=filename,
        kind=kind,
        status=status,
        content_hash=content_hash,
        summary=summary,
        tags=json_dumps(tags or []),
        chunk_count=chunk_count,
        created_at=now,
        updated_at=now,
    )
    async with get_session_factory()() as session:
        session.add(row)
        await session.commit()
    return row


async def get_document(document_id: str) -> Document | None:
    async with get_session_factory()() as session:
        return await session.get(Document, document_id)


async def update_document(document_id: str, **fields: Any) -> None:
    if "tags" in fields and not isinstance(fields["tags"], str):
        fields["tags"] = json_dumps(fields["tags"])
    fields.setdefault("updated_at", utcnow_iso())
    async with get_session_factory()() as session:
        row = await session.get(Document, document_id)
        if row is None:
            return
        for key, value in fields.items():
            setattr(row, key, value)
        await session.commit()


async def list_documents(
    *,
    status: str | None = None,
    tag: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> tuple[list[Document], int]:
    stmt: Select = select(Document)
    count_stmt = select(func.count()).select_from(Document)
    if status:
        stmt = stmt.where(Document.status == status)
        count_stmt = count_stmt.where(Document.status == status)
    if tag:
        pattern = f'%"{tag}"%'
        stmt = stmt.where(Document.tags.like(pattern))
        count_stmt = count_stmt.where(Document.tags.like(pattern))
    stmt = stmt.order_by(Document.created_at.desc()).limit(limit).offset(offset)
    async with get_session_factory()() as session:
        rows = list((await session.execute(stmt)).scalars())
        total = int((await session.execute(count_stmt)).scalar_one())
    return rows, total


async def find_document_by_hash(content_hash: str) -> Document | None:
    async with get_session_factory()() as session:
        result = await session.execute(
            select(Document).where(Document.content_hash == content_hash).limit(1)
        )
        return result.scalar_one_or_none()


async def delete_document(document_id: str) -> bool:
    """删除文档及其分块（先清 FTS 再删主表）。返回是否存在并被删除。"""
    async with get_session_factory()() as session:
        document = await session.get(Document, document_id)
        if document is None:
            return False
        await _clear_fts(session, document_id)
        await session.execute(delete(Chunk).where(Chunk.document_id == document_id))
        await session.delete(document)
        await session.commit()
    return True


async def _clear_fts(session: Any, document_id: str) -> None:
    """删除某文档在 FTS 索引中的全部行（必须在删除 chunks 之前执行）。"""
    await session.execute(
        text(
            "DELETE FROM chunks_fts WHERE chunk_id IN "
            "(SELECT id FROM chunks WHERE document_id = :document_id)"
        ),
        {"document_id": document_id},
    )


async def replace_document_chunks(
    document_id: str,
    chunks: list[Any],
    vectors: list[list[float]],
    embedding_model: str,
) -> int:
    """覆盖式写入分块与向量（先删后插），并同步分词后的 FTS 索引。"""
    if len(chunks) != len(vectors):
        raise ValueError("分块数与向量数不一致")
    now = utcnow_iso()
    async with get_session_factory()() as session:
        await _clear_fts(session, document_id)
        await session.execute(delete(Chunk).where(Chunk.document_id == document_id))
        for seq, (chunk, vector) in enumerate(zip(chunks, vectors)):
            session.add(
                Chunk(
                    id=chunk.chunk_id,
                    document_id=document_id,
                    seq=seq,
                    text=chunk.text,
                    embedding=json_dumps(vector),
                    embedding_model=embedding_model,
                    token_count=chunk.token_count,
                    position_start=chunk.position[0],
                    position_end=chunk.position[1],
                    created_at=now,
                )
            )
        for chunk in chunks:
            await session.execute(
                text("INSERT INTO chunks_fts(chunk_id, text) VALUES (:chunk_id, :text)"),
                {"chunk_id": chunk.chunk_id, "text": tokenized_text(chunk.text)},
            )
        await session.commit()
    return len(chunks)


async def list_chunks_for_model(model: str) -> list[Chunk]:
    async with get_session_factory()() as session:
        result = await session.execute(
            select(Chunk).where(Chunk.embedding_model == model)
        )
        return list(result.scalars())


async def list_all_chunks() -> list[Chunk]:
    async with get_session_factory()() as session:
        result = await session.execute(select(Chunk).order_by(Chunk.document_id, Chunk.seq))
        return list(result.scalars())


async def update_chunk_embedding(
    chunk_id: str, embedding: list[float], embedding_model: str
) -> None:
    async with get_session_factory()() as session:
        row = await session.get(Chunk, chunk_id)
        if row is None:
            return
        row.embedding = json_dumps(embedding)
        row.embedding_model = embedding_model
        await session.commit()


async def replace_all_chunk_embeddings(
    updates: list[tuple[str, list[float], str]],
    *,
    task_id: str | None = None,
    progress: dict[str, Any] | None = None,
) -> int:
    """单事务替换全部分块向量；可选地同时提交 completed 任务进度。"""
    if not updates:
        return 0
    async with get_session_factory()() as session:
        try:
            for chunk_id, embedding, embedding_model in updates:
                row = await session.get(Chunk, chunk_id)
                if row is None:
                    raise KeyError(f"chunk 不存在: {chunk_id}")
                row.embedding = json_dumps(embedding)
                row.embedding_model = embedding_model
            if task_id and progress is not None:
                task = await session.get(Task, task_id)
                if task is not None:
                    task.progress_json = json_dumps(progress)
            await session.commit()
        except Exception:
            await session.rollback()
            raise
    return len(updates)


# ---- app_settings（运行时配置单行读写） ----


async def get_app_setting(key: str) -> str | None:
    """读取一条运行时配置的原始 JSON 字符串；不存在返回 None。"""
    async with get_session_factory()() as session:
        row = await session.get(AppSetting, key)
        return row.value if row is not None else None


async def upsert_app_setting(key: str, value: str) -> None:
    """写入/覆盖一条运行时配置。"""
    async with get_session_factory()() as session:
        row = await session.get(AppSetting, key)
        if row is None:
            session.add(AppSetting(key=key, value=value, updated_at=utcnow_iso()))
        else:
            row.value = value
            row.updated_at = utcnow_iso()
        await session.commit()


async def delete_app_setting(key: str) -> None:
    """删除一条运行时配置（不存在时静默）。"""
    async with get_session_factory()() as session:
        row = await session.get(AppSetting, key)
        if row is not None:
            await session.delete(row)
            await session.commit()


# ---- 模型注册中心（P6） ----


async def get_model_provider(provider_key: str) -> ModelProvider | None:
    async with get_session_factory()() as session:
        result = await session.execute(
            select(ModelProvider).where(ModelProvider.key == provider_key)
        )
        return result.scalar_one_or_none()


async def get_model_provider_by_id(provider_id: int) -> ModelProvider | None:
    async with get_session_factory()() as session:
        return await session.get(ModelProvider, provider_id)


async def list_model_providers() -> list[ModelProvider]:
    async with get_session_factory()() as session:
        result = await session.execute(select(ModelProvider).order_by(ModelProvider.id.asc()))
        return list(result.scalars())


async def create_model_provider(**fields: Any) -> ModelProvider:
    now = utcnow_iso()
    row = ModelProvider(
        key=fields["key"],
        name=fields["name"],
        type=fields["type"],
        base_url=fields["base_url"],
        api_key=fields.get("api_key"),
        enabled=bool(fields.get("enabled", True)),
        timeout_s=float(fields.get("timeout_s", 60.0)),
        extra_json=fields.get("extra_json"),
        health="unknown",
        created_at=now,
        updated_at=now,
    )
    async with get_session_factory()() as session:
        session.add(row)
        await session.commit()
    return row


async def update_model_provider(provider_key: str, **fields: Any) -> ModelProvider | None:
    async with get_session_factory()() as session:
        result = await session.execute(
            select(ModelProvider).where(ModelProvider.key == provider_key)
        )
        row = result.scalar_one_or_none()
        if row is None:
            return None
        for key, value in fields.items():
            setattr(row, key, value)
        row.updated_at = utcnow_iso()
        await session.commit()
    return row


async def update_model_provider_health(
    provider_key: str, *, health: str, last_error: str | None
) -> None:
    async with get_session_factory()() as session:
        result = await session.execute(
            select(ModelProvider).where(ModelProvider.key == provider_key)
        )
        row = result.scalar_one_or_none()
        if row is None:
            return
        row.health = health
        row.last_error = last_error
        row.last_check_at = utcnow_iso()
        await session.commit()


async def delete_model_provider(provider_key: str) -> bool:
    async with get_session_factory()() as session:
        result = await session.execute(
            select(ModelProvider).where(ModelProvider.key == provider_key)
        )
        row = result.scalar_one_or_none()
        if row is None:
            return False
        await session.delete(row)
        await session.commit()
    return True


async def count_registered_models_for_provider(provider_id: int) -> int:
    async with get_session_factory()() as session:
        stmt = (
            select(func.count())
            .select_from(ModelRegistry)
            .where(ModelRegistry.provider_id == provider_id)
        )
        return int((await session.execute(stmt)).scalar_one())


async def get_registered_model(model_key: str) -> ModelRegistry | None:
    async with get_session_factory()() as session:
        result = await session.execute(
            select(ModelRegistry).where(ModelRegistry.key == model_key)
        )
        return result.scalar_one_or_none()


async def list_registered_models(*, role: str | None = None) -> list[ModelRegistry]:
    stmt: Select = select(ModelRegistry)
    if role:
        stmt = stmt.where(ModelRegistry.role == role)
    stmt = stmt.order_by(ModelRegistry.role.asc(), ModelRegistry.key.asc())
    async with get_session_factory()() as session:
        result = await session.execute(stmt)
        return list(result.scalars())


async def create_registered_model(**fields: Any) -> ModelRegistry:
    now = utcnow_iso()
    tags = fields.get("tags")
    row = ModelRegistry(
        key=fields["key"],
        provider_id=int(fields["provider_id"]),
        model_id=fields["model_id"],
        display_name=fields.get("display_name") or fields["model_id"],
        role=fields["role"],
        tags_json=json_dumps(tags) if isinstance(tags, list) else (fields.get("tags_json") or "[]"),
        enabled=bool(fields.get("enabled", True)),
        context=fields.get("context"),
        params_b=fields.get("params_b"),
        quant=fields.get("quant"),
        dim=fields.get("dim"),
        capabilities=fields.get("capabilities") or "chat,stream",
        temperature=fields.get("temperature"),
        max_tokens=fields.get("max_tokens"),
        keep_alive=fields.get("keep_alive"),
        slot_type=fields.get("slot_type") or "resident",
        provider_extra_json=fields.get("provider_extra_json"),
        input_cost_per_million=float(fields.get("input_cost_per_million") or 0.0),
        output_cost_per_million=float(fields.get("output_cost_per_million") or 0.0),
        notes=fields.get("notes"),
        created_at=now,
        updated_at=now,
    )
    async with get_session_factory()() as session:
        session.add(row)
        await session.commit()
    return row


async def update_registered_model(model_key: str, **fields: Any) -> ModelRegistry | None:
    if "tags" in fields:
        fields["tags_json"] = json_dumps(fields.pop("tags"))
    async with get_session_factory()() as session:
        result = await session.execute(
            select(ModelRegistry).where(ModelRegistry.key == model_key)
        )
        row = result.scalar_one_or_none()
        if row is None:
            return None
        for key, value in fields.items():
            setattr(row, key, value)
        row.updated_at = utcnow_iso()
        await session.commit()
    return row


async def delete_registered_model(model_key: str) -> bool:
    async with get_session_factory()() as session:
        result = await session.execute(
            select(ModelRegistry).where(ModelRegistry.key == model_key)
        )
        row = result.scalar_one_or_none()
        if row is None:
            return False
        await session.delete(row)
        await session.commit()
    return True


async def keyword_search(query: str, limit: int = 5) -> list[Chunk]:
    """FTS5 MATCH 检索（query 须为分词后的 MATCH 表达式）；FTS 表不可用时返回空。"""
    sql = text(
        """
        SELECT c.id
        FROM chunks_fts f
        JOIN chunks c ON c.id = f.chunk_id
        WHERE chunks_fts MATCH :query
        ORDER BY bm25(chunks_fts)
        LIMIT :limit
        """
    )
    async with get_session_factory()() as session:
        result = await session.execute(sql, {"query": query, "limit": limit})
        ids = [row[0] for row in result.fetchall()]
        if not ids:
            return []
        rows = await session.execute(select(Chunk).where(Chunk.id.in_(ids)))
        by_id = {row.id: row for row in rows.scalars()}
        return [by_id[chunk_id] for chunk_id in ids if chunk_id in by_id]


# ---- P7：模型调用日志 ----


async def insert_model_call_log(record: CallRecord) -> None:
    """写入单条模型调用日志摘要。"""
    row = ModelCallLog(
        id=new_id(),
        call_id=record.call_id,
        ts_queued=record.ts_queued,
        ts_started=record.ts_started,
        ts_finished=record.ts_finished,
        source=record.source,
        priority=record.priority,
        request_id=record.request_id,
        message_id=record.message_id,
        task_id=record.task_id,
        run_id=record.run_id,
        agent_id=record.agent_id,
        api_key_id=getattr(record, "api_key_id", None),
        subject=getattr(record, "subject", None),
        estimated=getattr(record, "estimated", False),
        cost_amount=getattr(record, "cost_amount", 0.0),
        target=record.target,
        registry_key=record.registry_key,
        provider_key=record.provider_key,
        model_id=record.model_id,
        op=record.op,
        status=record.status,
        attempt=record.attempt,
        error_type=record.error_type,
        http_status=record.http_status,
        queue_wait_ms=record.queue_wait_ms,
        ttft_ms=record.ttft_ms,
        duration_ms=record.duration_ms,
        prompt_tokens=record.prompt_tokens,
        completion_tokens=record.completion_tokens,
        tokens_per_sec=record.tokens_per_sec,
        batch_size=record.batch_size,
        prompt_preview=record.prompt_preview,
        output_preview=record.output_preview,
        options_json=record.options_json,
        detail_ref=record.detail_ref,
    )
    async with get_session_factory()() as session:
        session.add(row)
        await session.commit()


async def count_model_call_logs(
    *,
    provider_key: str | None = None,
    registry_key: str | None = None,
    status: str | None = None,
    source: str | None = None,
    run_id: str | None = None,
    since: str | None = None,
) -> int:
    conditions = [ModelCallLog.source != CallSource.PROBE]
    for column, value in (
        (ModelCallLog.provider_key, provider_key),
        (ModelCallLog.registry_key, registry_key),
        (ModelCallLog.status, status),
        (ModelCallLog.source, source),
        (ModelCallLog.run_id, run_id),
    ):
        if value:
            conditions.append(column == value)
    if since:
        conditions.append(ModelCallLog.ts_started >= since)
    async with get_session_factory()() as session:
        return int((await session.execute(
            select(func.count()).select_from(ModelCallLog).where(*conditions)
        )).scalar_one())


async def query_model_call_logs(
    *,
    limit: int = 100,
    offset: int = 0,
    provider_key: str | None = None,
    registry_key: str | None = None,
    status: str | None = None,
    source: str | None = None,
    run_id: str | None = None,
    since: str | None = None,
) -> list[dict[str, Any]]:
    """查询模型调用日志（返回 dict 列表，避免循环引用 Pydantic 模型）。"""
    stmt: Select = select(ModelCallLog)
    # 检测/检活/基准测试等内部探查不存在「调用日志」语义，一律不展示
    stmt = stmt.where(ModelCallLog.source != CallSource.PROBE)
    for column, value in (
        (ModelCallLog.provider_key, provider_key),
        (ModelCallLog.registry_key, registry_key),
        (ModelCallLog.status, status),
        (ModelCallLog.source, source),
        (ModelCallLog.run_id, run_id),
    ):
        if value:
            stmt = stmt.where(column == value)
    if since:
        stmt = stmt.where(ModelCallLog.ts_started >= since)
    stmt = stmt.order_by(ModelCallLog.ts_started.desc()).limit(limit).offset(offset)

    async with get_session_factory()() as session:
        result = await session.execute(stmt)
        rows = list(result.scalars())

    return [_call_log_to_dict(r) for r in rows]


def _call_log_to_dict(r: ModelCallLog) -> dict[str, Any]:
    return {
        "id": r.id,
        "call_id": r.call_id,
        "ts_queued": r.ts_queued,
        "ts_started": r.ts_started,
        "ts_finished": r.ts_finished,
        "source": r.source,
        "priority": r.priority,
        "request_id": r.request_id,
        "message_id": r.message_id,
        "task_id": r.task_id,
        "run_id": r.run_id,
        "agent_id": r.agent_id,
        "api_key_id": getattr(r, "api_key_id", None),
        "subject": getattr(r, "subject", None),
        "estimated": bool(getattr(r, "estimated", False)),
        "cost_amount": float(getattr(r, "cost_amount", 0.0) or 0.0),
        "target": r.target,
        "registry_key": r.registry_key,
        "provider_key": r.provider_key,
        "model_id": r.model_id,
        "op": r.op,
        "status": r.status,
        "attempt": r.attempt,
        "error_type": r.error_type,
        "http_status": r.http_status,
        "queue_wait_ms": r.queue_wait_ms,
        "ttft_ms": r.ttft_ms,
        "duration_ms": r.duration_ms,
        "prompt_tokens": r.prompt_tokens,
        "completion_tokens": r.completion_tokens,
        "tokens_per_sec": r.tokens_per_sec,
        "batch_size": r.batch_size,
        "prompt_preview": r.prompt_preview,
        "output_preview": r.output_preview,
        "options_json": r.options_json,
        "detail_ref": r.detail_ref,
    }


async def model_call_log_stats(*, since: str | None = None) -> dict[str, Any]:
    """模型调用统计（RED 口径）。"""
    async with get_session_factory()() as session:
        base = select(ModelCallLog).where(ModelCallLog.source != CallSource.PROBE)
        if since:
            base = base.where(ModelCallLog.ts_started >= since)
        # 所有聚合都必须基于同一个子查询的列，
        # 否则 ORM 会把 model_call_log 再次加入 FROM，形成笛卡尔积导致统计翻倍。
        sub = base.subquery()

        # 总量
        total_stmt = select(func.count()).select_from(sub)
        total = int((await session.execute(total_stmt)).scalar_one())

        if total == 0:
            return {
                "total": 0,
                "success": 0,
                "error": 0,
                "total_prompt_tokens": 0,
                "total_completion_tokens": 0,
                "avg_duration_ms": 0,
                "avg_queue_wait_ms": 0,
                "by_provider": {},
                "by_op": {},
            }

        # 状态分布
        status_stmt = select(sub.c.status, func.count()).group_by(sub.c.status)
        status_rows = (await session.execute(status_stmt)).all()
        by_status = {s: c for s, c in status_rows}

        # Provider 分布
        provider_stmt = select(sub.c.provider_key, func.count()).group_by(sub.c.provider_key)
        provider_rows = (await session.execute(provider_stmt)).all()
        by_provider = {p: c for p, c in provider_rows}

        # OP 分布
        op_stmt = select(sub.c.op, func.count()).group_by(sub.c.op)
        op_rows = (await session.execute(op_stmt)).all()
        by_op = {o: c for o, c in op_rows}

        # Token 总和 + 平均耗时
        tokens_stmt = select(
            func.coalesce(func.sum(sub.c.prompt_tokens), 0),
            func.coalesce(func.sum(sub.c.completion_tokens), 0),
            func.coalesce(func.avg(sub.c.duration_ms), 0),
            func.coalesce(func.avg(sub.c.queue_wait_ms), 0),
        ).select_from(sub)
        tokens_row = (await session.execute(tokens_stmt)).one()

    return {
        "total": total,
        "success": by_status.get("ok", 0),
        "error": sum(c for s, c in by_status.items() if s != "ok"),
        "total_prompt_tokens": int(tokens_row[0] or 0),
        "total_completion_tokens": int(tokens_row[1] or 0),
        "avg_duration_ms": float(tokens_row[2] or 0),
        "avg_queue_wait_ms": float(tokens_row[3] or 0),
        "by_provider": by_provider,
        "by_op": by_op,
    }
