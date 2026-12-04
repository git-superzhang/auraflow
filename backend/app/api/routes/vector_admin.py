"""向量层配置页 API（7 个二级 tab 的后端）：/api/vector/*。
依赖：VectorLayer / VectorStore（app.state 注入）、schemas.vector。
关系：配置页唯一写入口；与其余 /api/* 一致需单管理员 JWT 鉴权，tenant 仅作路由标签。
"""

from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse

from app.api.deps import require_user
from app.api.errors import ApiError
from app.infra.embedding import EmbeddingCompatibilityError, EmbeddingTooLong
from app.infra.gateway.context import CallContext, CallSource, Priority, use_call_context
from app.infra.vector_layer import VectorLayer, tenant_scope
from app.infra.vector_params import spec_for
from app.schemas.vector import (
    BatchTombstoneRequest,
    BlacklistEntry,
    HealthResponse,
    MetricBucket,
    MetricOverview,
    MetricsResponse,
    OverrideCreateRequest,
    ParamItem,
    ParamsClearRequest,
    ParamsUpdateRequest,
    ReindexResponse,
    RestoreSampleRequest,
    RouteFeedbackRequest,
    RouteLogItem,
    RouteLogPage,
    SampleItem,
    SamplePage,
    SampleReportRequest,
    TaskHealth,
    TaskInfo,
    TaskToggleRequest,
    TaskUpsertRequest,
    VectorTestRequest,
)

router = APIRouter(
    prefix="/api/vector", tags=["vector"], dependencies=[Depends(require_user)]
)

# 监控时间窗与分桶粒度：24h 默认按小时，7d/30d 默认按天
_RANGE_DELTAS = {
    "24h": timedelta(hours=24),
    "7d": timedelta(days=7),
    "30d": timedelta(days=30),
}


def _layer(request: Request) -> VectorLayer:
    layer = getattr(request.app.state, "vector_layer", None)
    if layer is None:
        raise HTTPException(status_code=503, detail="向量层未启用")
    return layer


def _task_info(store, name: str) -> TaskInfo:
    config = store.get_task(name)
    if config is None:
        raise HTTPException(status_code=404, detail=f"task 不存在: {name}")
    raw = store._registry["tasks"].get(name) or {}
    scoped = [item for item in store.iter_items(task=name)]
    observe_days = int(store.param("vector.observe_days", name) or 7)
    active_items = [item for item in store.iter_items() if item.get("status") == "active"]
    total_active = len(active_items)
    tenant_active = sum(1 for item in active_items if item.get("tenant") == config.tenant)
    last_hit_at = max(
        (item.get("last_hit_at") for item in scoped if item.get("last_hit_at")),
        default=None,
    )
    return TaskInfo(
        task=name,
        tenant=config.tenant,
        label_set=config.label_set,
        label_descriptions=config.label_descriptions,
        sim_th=config.sim_th,
        gap_th=config.gap_th,
        sample_count=config.sample_count,
        max_samples=config.max_samples,
        enabled=config.enabled,
        last_recalc_at=config.last_recalc_at,
        last_recalc_reason=raw.get("last_recalc_reason"),
        conf_high=float(store.param("vector.conf_high", name) or 0.7),
        recheck_rate=float(store.param("vector.recheck_rate.d1_high", name) or 0.05),
        quarantined=sum(1 for item in scoped if item.get("status") == "quarantined"),
        observing=sum(
            1
            for item in scoped
            if item.get("status") == "active"
            and int(item.get("active_days", 0) or 0) < observe_days
        ),
        sample_share=(tenant_active / total_active) if total_active else 0.0,
        last_hit_at=str(last_hit_at) if last_hit_at else None,
        params=config.params,
    )


def _sample(raw: dict) -> SampleItem:
    return SampleItem(
        id=str(raw.get("id", "")),
        task=str(raw.get("task", "")),
        text=str(raw.get("text", "")),
        label=str(raw.get("label", "")),
        status=str(raw.get("status", "")),
        protected=bool(raw.get("protected", False)),
        source=str(raw.get("source", "auto")),
        hit_count=int(raw.get("hit_count", 0) or 0),
        last_hit_at=raw.get("last_hit_at"),
        created_at=raw.get("created_at"),
        active_days=int(raw.get("active_days", 0) or 0),
        consistency=float(raw.get("consistency", 1.0) or 0.0),
        confirmations=int(raw.get("confirmations", 0) or 0),
        quarantine_reason=raw.get("quarantine_reason"),
        weight=float(raw.get("weight", 1.0) or 1.0),
        supersedes=list(raw.get("supersedes") or []),
        suggested_label=raw.get("suggested_label"),
        quarantined_at=raw.get("quarantined_at"),
    )


# ---- tab 1：租户 / task ----


@router.get("/tasks", response_model=list[TaskInfo])
def list_tasks(request: Request) -> list[TaskInfo]:
    store = _layer(request).store
    return [_task_info(store, name) for name in store.task_names()]


@router.post("/tasks", response_model=TaskInfo)
def upsert_task(payload: TaskUpsertRequest, request: Request) -> TaskInfo:
    store = _layer(request).store
    store.upsert_task(
        payload.task,
        tenant=payload.tenant,
        label_set=payload.label_set,
        max_samples=payload.max_samples,
        label_descriptions=payload.label_descriptions,
    )
    return _task_info(store, payload.task)


@router.get("/tasks/{task}/window")
def task_window(task: str, request: Request) -> dict:
    store = _layer(request).store
    if store.get_task(task) is None:
        raise HTTPException(status_code=404, detail=f"task 不存在: {task}")
    return store.window_stats(task)


@router.patch("/tasks/{task}", response_model=TaskInfo)
def toggle_task(task: str, payload: TaskToggleRequest, request: Request) -> TaskInfo:
    store = _layer(request).store
    try:
        store.set_enabled(task, payload.enabled)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"task 不存在: {task}") from None
    return _task_info(store, task)


# ---- tab 2：路由日志 ----


@router.get("/logs", response_model=RouteLogPage)
async def list_logs(
    request: Request,
    tenant: str | None = None,
    task: str | None = None,
    stage: str | None = None,
    since: str | None = None,
    hit: bool | None = None,
    q: str | None = None,
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> RouteLogPage:
    try:
        rows, total = await _layer(request).store.query_routes(
            tenant=tenant,
            task=task,
            stage=stage,
            since=since,
            hit=hit,
            q=q,
            limit=limit,
            offset=offset,
        )
    except Exception as exc:  # noqa: BLE001 - 表未迁移时给出可操作错误而非 500
        raise HTTPException(
            status_code=503, detail="route_log 未初始化，请执行 alembic upgrade head"
        ) from exc
    return RouteLogPage(items=rows, total=total, limit=limit, offset=offset)


@router.get("/logs/{route_id}/replay")
async def replay_log(route_id: str, request: Request) -> dict:
    layer = _layer(request)
    row = await layer.store.get_route(route_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"日志不存在: {route_id}")
    service = getattr(request.app.state, "router_service", None)
    if service is None:
        raise HTTPException(status_code=503, detail="路由服务未启用")
    result = await service.route(row.get("text") or "", task=row.get("task"))
    return result.model_dump(mode="json")


@router.get("/logs/export", response_class=PlainTextResponse)
async def export_logs(
    request: Request,
    tenant: str | None = None,
    task: str | None = None,
    stage: str | None = None,
    limit: int = Query(default=5000, ge=1, le=50000),
) -> PlainTextResponse:
    try:
        rows, _ = await _layer(request).store.query_routes(
            tenant=tenant, task=task, stage=stage, limit=limit
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=503, detail="route_log 未初始化，请执行 alembic upgrade head"
        ) from exc
    columns = [
        "id", "ts", "tenant", "task", "text_hash", "stage", "intent", "confidence",
        "top_sim", "gap", "sim_th", "gap_th", "d1router_gap", "candidate_count", "hit",
        "writeback", "writeback_reason", "elapsed_ms", "source",
    ]
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=columns)
    writer.writeheader()
    for row in rows:
        writer.writerow({column: row.get(column) for column in columns})
    return PlainTextResponse(
        buffer.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="vector_route_log.csv"'},
    )


# ---- tab 8：监控 ----


def _bucket_floor(value: datetime, bucket: str) -> datetime:
    if bucket == "1h":
        return value.replace(minute=0, second=0, microsecond=0)
    return value.replace(hour=0, minute=0, second=0, microsecond=0)


def _percentile(sorted_values: list[int], ratio: float) -> int:
    if not sorted_values:
        return 0
    index = min(len(sorted_values) - 1, max(0, round((len(sorted_values) - 1) * ratio)))
    return sorted_values[index]


def _summarize(
    rows: list[dict], *, start: datetime, end: datetime, bucket: str | None
) -> tuple[dict, list[dict]]:
    """把时间窗内的日志聚合成概览与分桶时序；bucket=None 时只算概览。"""
    elapsed = sorted(int(row.get("elapsed_ms") or 0) for row in rows)
    total = len(rows)
    overview = {
        "total": total,
        "hit_rate": (sum(1 for row in rows if row.get("hit")) / total) if total else 0.0,
        "misroute_rate": (
            sum(1 for row in rows if row.get("feedback") == "misrouted") / total if total else 0.0
        ),
        "p50_ms": _percentile(elapsed, 0.5),
        "p95_ms": _percentile(elapsed, 0.95),
        "errors": sum(1 for row in rows if row.get("vector_error")),
        "writeback": sum(1 for row in rows if row.get("writeback")),
    }
    if bucket is None:
        return overview, []

    step = timedelta(hours=1) if bucket == "1h" else timedelta(days=1)
    buckets: dict[datetime, dict] = {}
    cursor = _bucket_floor(start, bucket)
    while cursor <= end:
        buckets[cursor] = {
            "ts": cursor.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "total": 0,
            "hit": 0,
            "by_stage": {},
            "elapsed": [],
            "errors": 0,
            "misrouted": 0,
        }
        cursor += step

    for row in rows:
        try:
            key = _bucket_floor(_parse_ts(str(row.get("ts", ""))), bucket)
        except ValueError:
            continue
        target = buckets.get(key)
        if target is None:
            continue
        target["total"] += 1
        target["hit"] += 1 if row.get("hit") else 0
        stage = str(row.get("stage") or "unknown")
        target["by_stage"][stage] = target["by_stage"].get(stage, 0) + 1
        target["elapsed"].append(int(row.get("elapsed_ms") or 0))
        target["errors"] += 1 if row.get("vector_error") else 0
        target["misrouted"] += 1 if row.get("feedback") == "misrouted" else 0

    result: list[dict] = []
    for key in sorted(buckets):
        raw = buckets[key]
        elapsed_in_bucket = sorted(raw.pop("elapsed"))
        raw["p50_ms"] = _percentile(elapsed_in_bucket, 0.5)
        raw["p95_ms"] = _percentile(elapsed_in_bucket, 0.95)
        result.append(raw)
    return overview, result


def _parse_ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


@router.get("/metrics", response_model=MetricsResponse)
async def metrics(
    request: Request,
    range_: str = Query(default="24h", alias="range"),
    bucket: str | None = Query(default=None),
    task: str | None = None,
) -> MetricsResponse:
    """路由质量监控：命中率 / 纠错率 / P50·P95 / 分层流向，含上一周期对比。"""
    if range_ not in _RANGE_DELTAS:
        raise HTTPException(status_code=400, detail="range 仅支持 24h / 7d / 30d")
    chosen = bucket or ("1h" if range_ == "24h" else "1d")
    if chosen not in {"1h", "1d"}:
        raise HTTPException(status_code=400, detail="bucket 仅支持 1h / 1d")

    end = datetime.now(timezone.utc)
    start = _bucket_floor(end - _RANGE_DELTAS[range_], chosen)
    prev_start = _bucket_floor(start - _RANGE_DELTAS[range_], chosen)

    def iso(value: datetime) -> str:
        return value.strftime("%Y-%m-%dT%H:%M:%SZ")

    store = _layer(request).store
    try:
        rows = await store.fetch_routes_between(iso(start), iso(end), task=task)
        prev_rows = await store.fetch_routes_between(iso(prev_start), iso(start), task=task)
    except Exception as exc:  # noqa: BLE001 - 表未迁移时给出可操作错误
        raise HTTPException(
            status_code=503, detail="route_log 未初始化，请执行 alembic upgrade head"
        ) from exc

    overview, buckets = _summarize(rows, start=start, end=end, bucket=chosen)
    previous, _ = _summarize(prev_rows, start=prev_start, end=start, bucket=None)
    return MetricsResponse(
        range=range_,
        bucket=chosen,
        since=iso(start),
        overview=MetricOverview(**overview),
        previous=MetricOverview(**previous),
        buckets=[MetricBucket(**item) for item in buckets],
    )


@router.post("/logs/{route_id}/feedback", response_model=RouteLogItem)
async def route_feedback(
    route_id: str, payload: RouteFeedbackRequest, request: Request
) -> RouteLogItem:
    """人工纠错标记；可选把正确标签写入 override 样本（protected，永不淘汰）。"""
    layer = _layer(request)
    store = layer.store
    row = await store.get_route(route_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"日志不存在: {route_id}")

    feedback = None if payload.feedback == "none" else payload.feedback
    correct_label = payload.correct_label if feedback == "misrouted" else None
    if feedback == "misrouted" and not correct_label:
        raise HTTPException(status_code=400, detail="标记误路由时必须提供 correct_label")

    if payload.apply_override and feedback == "misrouted" and correct_label:
        text = str(row.get("text") or "")
        if not text.strip():
            raise HTTPException(status_code=400, detail="日志缺少原文，无法写入纠错样本")
        try:
            vector = await layer.embed_for_index(text)
        except EmbeddingCompatibilityError as exc:
            raise ApiError(
                "embedding_space_incompatible", status_code=409,
                message=str(exc), details=exc.details,
            ) from exc
        except EmbeddingTooLong as exc:
            raise HTTPException(status_code=413, detail="文本超过 embedding 长度上限") from exc
        except Exception as exc:  # noqa: BLE001 - 统一 502，避免泄露内部异常
            raise HTTPException(status_code=502, detail="向量化失败") from exc
        store.append_override(
            {
                "id": uuid.uuid4().hex,
                "tenant": row.get("tenant") or "default",
                "task": row.get("task") or "",
                "text": text,
                "text_hash": row.get("text_hash")
                or hashlib.sha256(text.encode("utf-8")).hexdigest(),
                "label": correct_label,
                "vector": vector,
                "embedding_model": layer.model,
            }
        )
        await layer.ensure_index()

    updated = await store.set_route_feedback(route_id, feedback, correct_label)
    if updated is None:
        raise HTTPException(status_code=404, detail=f"日志不存在: {route_id}")
    return RouteLogItem(**updated)


@router.post("/test")
async def vector_test(payload: VectorTestRequest, request: Request) -> dict:
    """在线测试：显式传入 tenant + task，样本与线上隔离。"""
    layer = _layer(request)
    if layer.store.get_task(payload.task) is None:
        raise HTTPException(status_code=404, detail=f"task 不存在: {payload.task}")
    if layer.compatibility_error is not None:
        raise ApiError(
            "embedding_space_incompatible",
            status_code=409,
            message=str(layer.compatibility_error),
            details=layer.compatibility_error.details,
        )
    service = getattr(request.app.state, "router_service", None)
    if service is None:
        raise HTTPException(status_code=503, detail="路由服务未启用")
    # 在线测试属于模型检测，不是真实业务调用：probe 来源不写入调用日志。
    probe_ctx = CallContext(
        call_id=uuid.uuid4().hex,
        source=CallSource.PROBE,
        priority=Priority.SYSTEM,
    )
    with use_call_context(probe_ctx):
        async with tenant_scope(payload.tenant, payload.task):
            result = await service.route(
                payload.state,
                task=payload.task,
                tenant=payload.tenant,
                allow_writeback=False,  # 在线测试只读，不污染任何租户样本
            )
    return result.model_dump(mode="json")


# ---- 参数配置 ----


def _param_rows(store, task: str | None) -> list[ParamItem]:
    rows: list[ParamItem] = []
    for key in store.param_keys():
        spec = spec_for(key)
        rows.append(
            ParamItem(
                key=key,
                value=store.param(key, task),
                default=str(store.cfg.default_of(key) or ""),
                source=store.param_source(key, task),
                group=spec.group,
                label=spec.label,
                kind=spec.kind,
                description=spec.description,
                minimum=spec.minimum,
                maximum=spec.maximum,
                step=spec.step,
                readonly=spec.readonly,
                deprecated=spec.deprecated,
                advisory=spec.advisory,
            )
        )
    return rows


@router.get("/params/meta", response_model=list[ParamItem])
def params_meta(request: Request, task: str | None = None) -> list[ParamItem]:
    return _param_rows(_layer(request).store, task)


@router.get("/params", response_model=list[ParamItem])
def get_params(request: Request, task: str | None = None) -> list[ParamItem]:
    return _param_rows(_layer(request).store, task)


@router.put("/params", response_model=list[ParamItem])
def put_params(payload: ParamsUpdateRequest, request: Request) -> list[ParamItem]:
    store = _layer(request).store
    if payload.task and store.get_task(payload.task) is None:
        raise HTTPException(status_code=404, detail=f"task 不存在: {payload.task}")
    for key in payload.values:
        spec = spec_for(key)
        if spec.readonly:
            raise HTTPException(status_code=400, detail=f"只读参数不可修改: {key}")
        try:
            from app.infra.vector_params import coerce

            coerce(spec, payload.values[key])
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    for key, value in payload.values.items():
        store.set_param(key, value, payload.task)
    return _param_rows(store, payload.task)


@router.post("/params/clear", response_model=list[ParamItem])
def clear_params(payload: ParamsClearRequest, request: Request) -> list[ParamItem]:
    """清除参数覆盖以恢复默认：带 task 时删 task 级覆盖，否则删全局覆盖。

    只读参数同样允许清除残留覆盖（删除覆盖不等于修改值）。
    """
    store = _layer(request).store
    if payload.task and store.get_task(payload.task) is None:
        raise HTTPException(status_code=404, detail=f"task 不存在: {payload.task}")
    for key in payload.keys:
        store.clear_param(key, payload.task)
    return _param_rows(store, payload.task)


@router.get("/params/{task}", response_model=list[ParamItem])
def get_task_params(task: str, request: Request) -> list[ParamItem]:
    store = _layer(request).store
    if store.get_task(task) is None:
        raise HTTPException(status_code=404, detail=f"task 不存在: {task}")
    return _param_rows(store, task)


@router.put("/params/{task}", response_model=list[ParamItem])
def put_task_params(task: str, payload: ParamsUpdateRequest, request: Request) -> list[ParamItem]:
    return put_params(payload.model_copy(update={"task": task}), request)


# ---- tab 3：样本与隔离队列 ----


@router.get("/samples", response_model=SamplePage)
def list_samples(
    request: Request,
    task: str | None = None,
    status: str | None = None,
    source: str | None = None,
    protected: bool | None = None,
    observing: bool | None = None,
    q: str | None = None,
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> SamplePage:
    store = _layer(request).store
    items = store.list_samples(
        task=task,
        status=status,
        source=source,
        protected=protected,
        observing=observing,
        q=q,
    )
    total = len(items)
    page = items[offset : offset + limit]
    return SamplePage(
        items=[_sample(item) for item in page], total=total, limit=limit, offset=offset
    )


@router.post("/samples/tombstone-batch")
def tombstone_batch(payload: BatchTombstoneRequest, request: Request) -> dict[str, int]:
    layer = _layer(request)
    if layer.store.get_task(payload.task) is None:
        raise HTTPException(status_code=404, detail=f"task 不存在: {payload.task}")
    removed = layer.store.tombstone_batch(payload.task, payload.pattern)
    asyncio.run(layer.ensure_index())
    return {"removed": len(removed)}


@router.get("/quarantine", response_model=list[SampleItem])
def list_quarantine(request: Request, task: str | None = None) -> list[SampleItem]:
    store = _layer(request).store
    names = [task] if task else store.task_names()
    rows = [
        item
        for name in names
        for item in store.list_quarantined(name)
    ]
    return [_sample(item) for item in rows]


@router.post("/quarantine/{sample_id}/restore", response_model=SampleItem)
async def restore_quarantine(
    sample_id: str, request: Request, payload: RestoreSampleRequest | None = None
) -> SampleItem:
    layer = _layer(request)
    record = layer.store.restore(sample_id, payload.label if payload else None)
    if record is None:
        raise HTTPException(status_code=404, detail=f"样本不存在: {sample_id}")
    await layer.ensure_index()
    return _sample(record)


@router.post("/quarantine/{sample_id}/tombstone")
async def tombstone_quarantine(sample_id: str, request: Request) -> dict[str, bool]:
    layer = _layer(request)
    if layer.store.tombstone(sample_id) is None:
        raise HTTPException(status_code=404, detail=f"样本不存在: {sample_id}")
    await layer.ensure_index()
    return {"deleted": True}


@router.post("/quarantine/{sample_id}/blacklist", response_model=BlacklistEntry)
def blacklist_quarantine(sample_id: str, request: Request) -> BlacklistEntry:
    layer = _layer(request)
    record = next(
        (item for item in layer.store.iter_items() if item.get("id") == sample_id), None
    )
    if record is None:
        raise HTTPException(status_code=404, detail=f"样本不存在: {sample_id}")
    normalized = layer.normalize(str(record.get("text", "")))
    entry = {
        "tenant": str(record.get("tenant", "default")),
        "task": str(record.get("task", "")),
        "normalized": normalized,
        "label": str(record.get("label", "")),
    }
    layer.store.blacklist_upsert(**entry)
    return BlacklistEntry(**entry)


# ---- 参数/引擎操作 ----


@router.post("/admin/reset-threshold")
def admin_reset_threshold(request: Request, payload: dict | None = None) -> dict[str, list[str]]:
    task = (payload or {}).get("task")
    return {"reset": _layer(request).store.reset_thresholds(task)}


@router.post("/admin/rebuild", response_model=ReindexResponse)
async def admin_rebuild(request: Request) -> ReindexResponse:
    layer = _layer(request)
    await layer.ensure_index()
    indexed = len([item for item in layer.store.iter_items() if item.get("status") == "active"])
    return ReindexResponse(indexed=indexed, backend=layer.index.__class__.__name__)


@router.post("/admin/flush")
def admin_flush(request: Request) -> dict[str, bool]:
    layer = _layer(request)
    layer.store._write_emb()
    layer.store._write_registry()
    return {"flushed": True}


@router.post("/admin/restore-backend", response_model=ReindexResponse)
async def admin_restore_backend(request: Request) -> ReindexResponse:
    return await admin_rebuild(request)


@router.post("/samples/{sample_id}/quarantine", response_model=SampleItem)
async def quarantine_sample(
    sample_id: str,
    request: Request,
    payload: SampleReportRequest | None = None,
) -> SampleItem:
    layer = _layer(request)
    reason = payload.reason if payload is not None else "manual_report"
    record = layer.store.quarantine(sample_id, f"manual: {reason}")
    if record is None:
        raise HTTPException(status_code=404, detail=f"样本不存在: {sample_id}")
    await layer.ensure_index()
    return _sample(record)


@router.post("/samples/{sample_id}/restore", response_model=SampleItem)
async def restore_sample(sample_id: str, request: Request) -> SampleItem:
    layer = _layer(request)
    record = layer.store.restore(sample_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"样本不存在或已永久删除: {sample_id}")
    await layer.ensure_index()
    return _sample(record)


@router.delete("/samples/{sample_id}")
async def delete_sample(sample_id: str, request: Request) -> dict[str, bool]:
    """人工删除 = 永久墓碑：移出候选并把 text_hash 拉黑，不再复活。"""
    layer = _layer(request)
    record = layer.store.tombstone(sample_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"样本不存在: {sample_id}")
    await layer.ensure_index()
    return {"deleted": True}


@router.post("/overrides", response_model=SampleItem)
async def create_override(payload: OverrideCreateRequest, request: Request) -> SampleItem:
    layer = _layer(request)
    if layer.store.get_task(payload.task) is None:
        raise HTTPException(status_code=404, detail=f"task 不存在: {payload.task}")
    try:
        vector = await layer.embed_for_index(payload.text)
    except EmbeddingCompatibilityError as exc:
        raise ApiError(
            "embedding_space_incompatible", status_code=409,
            message=str(exc), details=exc.details,
        ) from exc
    except EmbeddingTooLong as exc:
        raise HTTPException(status_code=413, detail="文本超过 embedding 长度上限") from exc
    except Exception as exc:  # noqa: BLE001 - 统一转成 502，避免泄露内部异常
        raise HTTPException(status_code=502, detail="向量化失败") from exc
    record = layer.store.append_override(
        {
            "id": uuid.uuid4().hex,
            "tenant": payload.tenant,
            "task": payload.task,
            "text": payload.text,
            "text_hash": hashlib.sha256(payload.text.encode("utf-8")).hexdigest(),
            "label": payload.label,
            "vector": vector,
            "embedding_model": layer.model,
        }
    )
    await layer.ensure_index()
    return _sample(record)


# ---- tab 4：黑名单 ----


@router.get("/blacklist", response_model=list[BlacklistEntry])
def list_blacklist(request: Request) -> list[BlacklistEntry]:
    return [BlacklistEntry(**entry) for entry in _layer(request).store.blacklist_list()]


@router.put("/blacklist", response_model=BlacklistEntry)
def upsert_blacklist(payload: BlacklistEntry, request: Request) -> BlacklistEntry:
    _layer(request).store.blacklist_upsert(
        tenant=payload.tenant,
        task=payload.task,
        normalized=VectorLayer.normalize(payload.normalized),
        label=payload.label,
    )
    return payload


@router.delete("/blacklist")
def delete_blacklist(
    request: Request,
    tenant: str = Query(default="default"),
    task: str = Query(...),
    normalized: str = Query(...),
) -> dict[str, bool]:
    _layer(request).store.blacklist_delete(
        tenant=tenant, task=task, normalized=VectorLayer.normalize(normalized)
    )
    return {"deleted": True}


# ---- tab 5：健康度 ----


@router.get("/stats")
async def stats(request: Request) -> dict:
    layer = _layer(request)
    store = layer.store
    items = store.iter_items()
    try:
        rows, _ = await store.query_routes(limit=5000)
    except Exception:  # noqa: BLE001
        rows = []
    from app.services.route_monitoring import summarize_route_stats

    return summarize_route_stats(rows, items)


@router.get("/health", response_model=HealthResponse)
async def health(request: Request) -> HealthResponse:
    layer = _layer(request)
    store = layer.store
    # 与 TaskInfo.sample_count 口径一致：墓碑样本不计入样本数
    live_items = [item for item in store.iter_items() if item.get("status") != "tombstone"]

    tasks: list[TaskHealth] = []
    for name in store.task_names():
        config = store.get_task(name)
        if config is None:
            continue
        scoped = [item for item in live_items if item.get("task") == name]
        tasks.append(
            TaskHealth(
                task=name,
                sample_count=len(scoped),
                protected=sum(1 for item in scoped if item.get("protected")),
                active=sum(1 for item in scoped if item.get("status") == "active"),
                quarantined=sum(1 for item in scoped if item.get("status") == "quarantined"),
                sim_th=config.sim_th,
                gap_th=config.gap_th,
                last_recalc_at=config.last_recalc_at,
            )
        )

    try:
        rows, _ = await store.query_routes(limit=500)
    except Exception:  # noqa: BLE001 - 日志表未就绪时健康度仍需可用
        rows = []
    sample_requests = len(rows)
    return HealthResponse(
        tasks=tasks,
        total_samples=len(live_items),
        sample_requests=sample_requests,
        hit_rate=(sum(1 for row in rows if row["hit"]) / sample_requests) if rows else 0.0,
        avg_elapsed_ms=(
            sum(row["elapsed_ms"] for row in rows) / sample_requests if rows else 0.0
        ),
    )


@router.post("/reindex", response_model=ReindexResponse)
async def reindex(request: Request) -> ReindexResponse:
    layer = _layer(request)
    await layer.ensure_index()
    return ReindexResponse(
        indexed=len(layer.store.iter_items()), backend=type(layer.index).__name__
    )
