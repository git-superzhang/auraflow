"""P4 路由评测集、配置版本、影子/灰度与回滚 API。"""

from __future__ import annotations

import csv
import io
import json
import time
from typing import Any

from fastapi import APIRouter, Body, Depends, File, Query, Request, UploadFile
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select, text

from app.api.deps import require_user
from app.api.errors import ApiError
from app.db import repo
from app.db.models import (
    RouteEvaluationRun,
    RouteEvaluationSample,
    RouteEvaluationSet,
    RouterConfigVersion,
    RouterRolloutRule,
    RouterShadowLog,
)
from app.db.session import get_session_factory
from app.infra.router_service import RouterService
from app.runtime_settings import get_runtime_settings
from app.schemas.settings import RuntimeSettingsPayload
from app.services.route_evaluation import (
    classification_metrics,
    config_diff,
    deep_merge,
    normalized_runtime_snapshot,
)

router = APIRouter(prefix="/api/router-evaluation", tags=["router_evaluation"], dependencies=[Depends(require_user)])


class EvaluationSetCreate(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    task: str = "general_chat"
    samples: list[dict] = Field(default_factory=list)


class SampleCreate(BaseModel):
    input: str = Field(min_length=1)
    expected_label: str = Field(min_length=1)
    tags: list[str] = Field(default_factory=list)


class BadcaseCreate(BaseModel):
    # set_id 与 evaluation_set_id 等价；都不传时按 task 找/建显式 badcase 集。
    set_id: str | None = None
    evaluation_set_id: str | None = None
    input: str | None = None
    expected_label: str | None = None
    correct_label: str | None = None
    tags: list[str] = Field(default_factory=list)
    run_id: str | None = None
    sample_id: str | None = None
    route_log_id: str | None = None
    task: str | None = None
    actual_label: str | None = None
    reason: str | None = None


class RolloutRequest(BaseModel):
    task: str = Field(min_length=1, max_length=64)
    mode: str = Field(pattern="^(stable|shadow|percentage)$")
    candidate_version: int | None = None
    percentage: int = Field(default=0, ge=0, le=100)


class VersionCreate(BaseModel):
    # 不传时保存当前完整运行时配置；传入时原样保存完整配置对象。
    snapshot: dict[str, Any] | None = None
    operator: str | None = None
    source: str | None = None


class VersionAction(BaseModel):
    operator: str | None = None
    task: str | None = None
    # 回滚默认停止灰度/影子，保证后续新请求走 stable；可显式关闭。
    stop_rollout: bool = True


class EvaluationRunRequest(BaseModel):
    config_version: int | str | None = None
    version: int | str | None = None


def _sample(row: RouteEvaluationSample) -> dict:
    return {
        "id": row.id,
        "input": row.input_text,
        "expected_label": row.expected_label,
        "tags": json.loads(row.tags_json or "[]"),
        "source": row.source,
    }


def _set_item(row: RouteEvaluationSet) -> dict:
    return {
        "id": row.id,
        "name": row.name,
        "task": row.task,
        "sample_count": row.sample_count,
        "source": row.source,
        "created_at": row.created_at,
    }


def _version_item(row: RouterConfigVersion, *, include_snapshot: bool = True) -> dict:
    source = row.source or "manual"
    action, separator, target = source.partition(":")
    item = {
        "id": row.id,
        "version": row.version,
        "diff": json.loads(row.diff_json or "{}"),
        "operator": row.operator,
        "source": source,
        "action": action if separator else source,
        "created_at": row.created_at,
    }
    if separator and target.isdigit():
        item["target_version"] = int(target)
        if action == "rollback":
            item["rolled_back_to"] = int(target)
    if include_snapshot:
        item["snapshot"] = json.loads(row.snapshot_json or "{}")
    return item


def _operator(user: dict[str, Any] | None, explicit: str | None = None) -> str:
    value = explicit or (user or {}).get("username") or (user or {}).get("sub") or "unknown"
    return str(value)[:128]


def _normalize_samples(items: list[dict[str, Any]], *, default_source: str) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            raise ApiError("validation_error", message="每个样本必须是 JSON object")
        input_text = item.get("input") or item.get("text")
        expected = item.get("expected_label") or item.get("label")
        if not input_text or not expected:
            raise ApiError("validation_error", message="每个样本必须包含 input/expected_label")
        tags = item.get("tags") or []
        if isinstance(tags, str):
            tags = [tag for tag in tags.split("|") if tag]
        if not isinstance(tags, list):
            raise ApiError("validation_error", message="样本 tags 必须是数组或 | 分隔字符串")
        normalized.append({
            "input": str(input_text),
            "expected_label": str(expected),
            "tags": [str(tag) for tag in tags],
            "source": str(item.get("source") or default_source),
        })
    return normalized


async def _append_samples(
    session,
    set_id: str,
    samples: list[dict[str, Any]],
    *,
    default_source: str,
) -> list[str]:
    row = await session.get(RouteEvaluationSet, set_id)
    if row is None:
        raise ApiError("not_found", message="评测集不存在")
    normalized = _normalize_samples(samples, default_source=default_source)
    sample_ids: list[str] = []
    for item in normalized:
        sample_id = repo.new_id()
        sample_ids.append(sample_id)
        session.add(RouteEvaluationSample(
            id=sample_id,
            evaluation_set_id=set_id,
            input_text=item["input"],
            expected_label=item["expected_label"],
            tags_json=json.dumps(item["tags"], ensure_ascii=False),
            source=item["source"],
        ))
    row.sample_count = int(row.sample_count or 0) + len(normalized)
    return sample_ids


async def _latest_version(session) -> RouterConfigVersion | None:
    return (await session.execute(
        select(RouterConfigVersion).order_by(RouterConfigVersion.version.desc()).limit(1)
    )).scalar_one_or_none()


async def _append_version(
    snapshot: dict[str, Any],
    *,
    operator: str,
    source: str,
    max_retries: int = 20,
) -> RouterConfigVersion:
    """以 (SELECT MAX + INSERT + IntegrityError 重试) 的方式原子化创建版本。

    RouterConfigVersion.version 有唯一约束，SQLite WAL 下并发 commit 会排队；
    若多个请求同时读到相同 MAX，后到者触发 IntegrityError，回滚后让出事件循环
    再重试即可。
    """
    import asyncio
    from sqlalchemy.exc import IntegrityError

    factory = get_session_factory()
    last_error: Exception | None = None
    for attempt in range(max_retries):
        async with factory() as session:
            latest = await _latest_version(session)
            version = int(latest.version if latest else 0) + 1
            if latest is not None:
                before = json.loads(latest.snapshot_json)
            else:
                before = get_runtime_settings().payload.model_dump(mode="json")
            if not isinstance(before, dict):
                before = {}
            row = RouterConfigVersion(
                id=repo.new_id(),
                version=version,
                snapshot_json=json.dumps(snapshot, ensure_ascii=False),
                diff_json=json.dumps(config_diff(before, snapshot), ensure_ascii=False),
                operator=operator,
                source=source[:32],
            )
            session.add(row)
            try:
                await session.commit()
                await session.refresh(row)
                return row
            except IntegrityError as exc:
                await session.rollback()
                last_error = exc
                if attempt == max_retries - 1:
                    raise
                # 让出事件循环，让其他等待 commit 的协程先执行下一次 SELECT MAX
                await asyncio.sleep(0)
    assert last_error is not None
    raise last_error  # pragma: no cover - 被 max_retries-1 的 raise 覆盖


async def _find_version(session, reference: str | int) -> RouterConfigVersion:
    text = str(reference)
    if text.isdigit():
        query = select(RouterConfigVersion).where(RouterConfigVersion.version == int(text))
    else:
        query = select(RouterConfigVersion).where(RouterConfigVersion.id == text)
    row = (await session.execute(query)).scalar_one_or_none()
    if row is None:
        raise ApiError("not_found", message="配置版本不存在")
    return row


@router.get("/sets")
async def list_sets() -> dict:
    async with get_session_factory()() as session:
        rows = list((await session.execute(select(RouteEvaluationSet).order_by(RouteEvaluationSet.created_at.desc()))).scalars())
    return {"items": [_set_item(row) for row in rows]}


@router.post("/sets", status_code=201)
async def create_set(body: EvaluationSetCreate) -> dict:
    # 先完整校验，避免非法样本留下半个评测集。
    samples = _normalize_samples(body.samples, default_source="manual")
    set_id = repo.new_id()
    async with get_session_factory()() as session:
        row = RouteEvaluationSet(
            id=set_id, name=body.name, task=body.task,
            sample_count=len(samples), source="manual",
        )
        session.add(row)
        for item in samples:
            session.add(RouteEvaluationSample(
                id=repo.new_id(), evaluation_set_id=set_id,
                input_text=item["input"], expected_label=item["expected_label"],
                tags_json=json.dumps(item["tags"], ensure_ascii=False),
                source=item["source"],
            ))
        await session.commit()
    return {"id": set_id, "sample_count": len(samples)}


@router.post("/sets/import", status_code=201)
async def import_set(
    file: UploadFile = File(...),
    task: str = "general_chat",
    name: str | None = None,
    set_id: str | None = None,
) -> dict:
    raw = (await file.read())[:10_000_000]
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ApiError("validation_error", message="导入文件必须是 UTF-8 编码") from exc
    samples: list[dict[str, Any]] = []
    try:
        if (file.filename or "").lower().endswith(".json"):
            data = json.loads(text)
            if isinstance(data, dict):
                data = data.get("samples") or []
            if not isinstance(data, list):
                raise ValueError("JSON 顶层必须是数组或包含 samples 数组")
            for item in data:
                if not isinstance(item, dict):
                    raise ValueError("JSON 样本必须是对象")
                samples.append({
                    "input": item.get("input") or item.get("text"),
                    "expected_label": item.get("expected_label") or item.get("label"),
                    "tags": item.get("tags") or [],
                    "source": "import",
                })
        else:
            reader = csv.DictReader(io.StringIO(text))
            for item in reader:
                samples.append({
                    "input": item.get("input") or item.get("text"),
                    "expected_label": item.get("expected_label") or item.get("label"),
                    "tags": [tag for tag in (item.get("tags") or "").split("|") if tag],
                    "source": "import",
                })
    except (ValueError, csv.Error, json.JSONDecodeError) as exc:
        raise ApiError("validation_error", message=f"导入文件解析失败: {exc}") from exc
    if not samples:
        raise ApiError("validation_error", message="导入文件没有有效样本")
    # 在开事务前统一校验 input/expected_label。
    samples = _normalize_samples(samples, default_source="import")

    async with get_session_factory()() as session:
        if set_id:
            sample_ids = await _append_samples(session, set_id, samples, default_source="import")
            added = len(sample_ids)
            target = await session.get(RouteEvaluationSet, set_id)
            assert target is not None
        else:
            set_id = repo.new_id()
            added = len(samples)
            target = RouteEvaluationSet(
                id=set_id,
                name=name or file.filename or "imported",
                task=task,
                sample_count=len(samples),
                source="import",
            )
            session.add(target)
            for item in samples:
                session.add(RouteEvaluationSample(
                    id=repo.new_id(), evaluation_set_id=set_id,
                    input_text=item["input"], expected_label=item["expected_label"],
                    tags_json=json.dumps(item["tags"], ensure_ascii=False),
                    source="import",
                ))
        await session.commit()
        result = _set_item(target)
    return {**result, "imported_count": added}


@router.get("/sets/{set_id}")
async def get_set(set_id: str) -> dict:
    async with get_session_factory()() as session:
        row = await session.get(RouteEvaluationSet, set_id)
        if row is None:
            raise ApiError("not_found", message="评测集不存在")
        return _set_item(row)


@router.get("/sets/{set_id}/samples")
async def list_samples(set_id: str, limit: int = Query(default=500, ge=1, le=10000)) -> dict:
    async with get_session_factory()() as session:
        if await session.get(RouteEvaluationSet, set_id) is None:
            raise ApiError("not_found", message="评测集不存在")
        rows = list((await session.execute(
            select(RouteEvaluationSample)
            .where(RouteEvaluationSample.evaluation_set_id == set_id)
            .order_by(text("route_evaluation_samples.rowid"))
            .limit(limit)
        )).scalars())
    return {"items": [_sample(row) for row in rows], "total": len(rows)}


@router.post("/sets/{set_id}/samples", status_code=201)
async def add_sample(set_id: str, body: SampleCreate) -> dict:
    async with get_session_factory()() as session:
        row = await session.get(RouteEvaluationSet, set_id)
        if row is None:
            raise ApiError("not_found", message="评测集不存在")
        sample_ids = await _append_samples(session, set_id, [body.model_dump()], default_source="manual")
        await session.commit()
        sample_id = sample_ids[0]
        count = row.sample_count
    return {"id": sample_id, "sample_id": sample_id, "set_id": set_id, "added": 1, "sample_count": count}


async def _badcase_from_run(session, body: BadcaseCreate) -> tuple[str | None, str | None, str | None]:
    if not body.run_id:
        return body.input, body.expected_label or body.correct_label, body.task
    run = await session.get(RouteEvaluationRun, body.run_id)
    if run is None:
        raise ApiError("not_found", message="评测运行不存在")
    evaluation_set = await session.get(RouteEvaluationSet, run.evaluation_set_id)
    run_task = evaluation_set.task if evaluation_set is not None else None
    results = json.loads(run.results_json or "[]")
    found: dict[str, Any] | None = None
    for item in results:
        if body.sample_id and item.get("sample_id") != body.sample_id:
            continue
        if body.input and item.get("input") != body.input:
            continue
        if body.sample_id or body.input:
            found = item
            break
        if item.get("actual") != item.get("expected"):
            found = item
            break
    if found is None:
        raise ApiError("not_found", message="运行结果中找不到指定样本")
    expected = body.expected_label or body.correct_label or found.get("expected")
    actual = body.actual_label or found.get("actual")
    tags = list(body.tags)
    if actual and f"actual:{actual}" not in tags:
        tags.append(f"actual:{actual}")
    body.tags = tags
    return str(found.get("input") or ""), str(expected or ""), body.task or run_task


@router.post("/badcases", status_code=201)
async def add_badcase(body: BadcaseCreate, request: Request) -> dict:
    """把一条人工确认的误路由显式加入评测集；绝不从自动写回隐式入集。"""
    set_id = body.set_id or body.evaluation_set_id
    async with get_session_factory()() as session:
        input_text, expected, task = await _badcase_from_run(session, body)

        route_task = body.task
        if body.route_log_id:
            layer = getattr(request.app.state, "vector_layer", None)
            store = getattr(layer, "store", None)
            if store is None:
                raise ApiError("validation_error", message="路由日志存储不可用")
            log_row = await store.get_route(body.route_log_id)
            if log_row is None:
                raise ApiError("not_found", message="路由日志不存在")
            input_text = input_text or log_row.get("text")
            expected = expected or log_row.get("correct_label")
            route_task = route_task or log_row.get("task")

        expected = expected or body.correct_label
        if not input_text or not expected:
            raise ApiError("validation_error", message="badcase 必须提供 input 和正确 expected_label/correct_label")

        target: RouteEvaluationSet | None = None
        if set_id:
            target = await session.get(RouteEvaluationSet, set_id)
            if target is None:
                raise ApiError("not_found", message="评测集不存在")
        else:
            effective_task = route_task or task or "general_chat"
            target = (await session.execute(
                select(RouteEvaluationSet).where(
                    RouteEvaluationSet.name == f"badcases:{effective_task}",
                    RouteEvaluationSet.task == effective_task,
                )
            )).scalar_one_or_none()
            if target is None:
                set_id = repo.new_id()
                target = RouteEvaluationSet(
                    id=set_id,
                    name=f"badcases:{effective_task}",
                    task=effective_task,
                    sample_count=0,
                    source="badcase",
                )
                session.add(target)

        tags = list(body.tags)
        if "badcase" not in tags:
            tags.append("badcase")
        if body.reason:
            tags.append(f"reason:{body.reason}")
        sample_id = repo.new_id()
        session.add(RouteEvaluationSample(
            id=sample_id,
            evaluation_set_id=target.id,
            input_text=str(input_text),
            expected_label=str(expected),
            tags_json=json.dumps(tags, ensure_ascii=False),
            source="badcase",
        ))
        target.sample_count = int(target.sample_count or 0) + 1
        await session.commit()
        count = target.sample_count
        resolved_set_id = target.id
    return {
        "id": sample_id,
        "sample_id": sample_id,
        "set_id": resolved_set_id,
        "source": "badcase",
        "sample_count": count,
    }


@router.post("/runs/{set_id}")
async def execute_evaluation(
    set_id: str,
    request: Request,
    config_version: str | None = None,
    body: EvaluationRunRequest | None = Body(default=None),
) -> dict:
    version_ref = config_version
    if version_ref is None and body is not None:
        version_ref = body.config_version if body.config_version is not None else body.version

    async with get_session_factory()() as session:
        evaluation_set = await session.get(RouteEvaluationSet, set_id)
        if evaluation_set is None:
            raise ApiError("not_found", message="评测集不存在")
        samples = list((await session.execute(
            select(RouteEvaluationSample).where(RouteEvaluationSample.evaluation_set_id == set_id)
        )).scalars())
        if not samples:
            raise ApiError("not_found", message="评测集为空")
        sample_snapshot = [
            {
                "id": sample.id,
                "input": sample.input_text,
                "expected_label": sample.expected_label,
            }
            for sample in samples
        ]
        candidate: RouterConfigVersion | None = None
        if version_ref is not None:
            candidate = await _find_version(session, version_ref)
        run = RouteEvaluationRun(
            id=repo.new_id(),
            evaluation_set_id=set_id,
            config_version_id=candidate.id if candidate else None,
            status="running",
        )
        session.add(run)
        await session.commit()
        run_id = run.id
        task = evaluation_set.task
        candidate_snapshot = json.loads(candidate.snapshot_json) if candidate else None
        candidate_number = candidate.version if candidate else None
        # 无候选版本时也固定本次 stable 的运行时配置，供 metrics 审计与复现。
        evaluated_config_snapshot = (
            candidate_snapshot
            if candidate_snapshot is not None
            else get_runtime_settings().payload.model_dump(mode="json")
        )

    results: list[dict[str, Any]] = []
    latencies: list[int] = []
    try:
        router_service = request.app.state.router_service
        for sample in sample_snapshot:
            started = time.perf_counter()
            kwargs: dict[str, Any] = {
                "task": task,
                "include_trace": False,
                "allow_writeback": False,
            }
            if isinstance(router_service, RouterService):
                # 离线评测固定 stable/指定候选配置，不写线上 route_log，也不受线上灰度影响。
                kwargs["_skip_rollout"] = True
                kwargs["_record_log"] = False
                kwargs["_config_snapshot"] = evaluated_config_snapshot
            result = await router_service.route(sample["input"], **kwargs)
            latencies.append(int((time.perf_counter() - started) * 1000))
            actual = result.intent.value if hasattr(result.intent, "value") else str(result.intent)
            results.append({
                "sample_id": sample["id"],
                "input": sample["input"],
                "expected": sample["expected_label"],
                "actual": actual,
                "model": result.model,
                "source": result.source,
                "confidence": result.confidence,
            })
    except Exception as exc:  # noqa: BLE001 - 必须落 failed，不能永久 running
        partial_metrics = classification_metrics(results, latencies)
        partial_metrics["error"] = f"{type(exc).__name__}: {exc}"
        async with get_session_factory()() as session:
            row = await session.get(RouteEvaluationRun, run_id)
            if row is not None:
                row.status = "failed"
                row.metrics_json = json.dumps(partial_metrics, ensure_ascii=False)
                row.results_json = json.dumps(results, ensure_ascii=False)
                row.finished_at = repo.utcnow_iso()
                await session.commit()
        raise ApiError("internal_error", message="评测执行失败，运行状态已标记为 failed") from exc

    metrics = classification_metrics(results, latencies)
    metrics["sample_count"] = len(sample_snapshot)
    metrics["config_snapshot"] = evaluated_config_snapshot
    if candidate_number is not None:
        metrics["config_version"] = candidate_number
    async with get_session_factory()() as session:
        row = await session.get(RouteEvaluationRun, run_id)
        assert row is not None
        row.status = "completed"
        row.metrics_json = json.dumps(metrics, ensure_ascii=False)
        row.results_json = json.dumps(results, ensure_ascii=False)
        row.finished_at = repo.utcnow_iso()
        await session.commit()
    return {"id": run_id, "status": "completed", "metrics": metrics, "results": results}


def _run_item(row: RouteEvaluationRun, *, include_results: bool = True) -> dict:
    metrics = json.loads(row.metrics_json or "{}")
    return {
        "id": row.id,
        "set_id": row.evaluation_set_id,
        "evaluation_set_id": row.evaluation_set_id,
        "config_version_id": row.config_version_id,
        "status": row.status,
        "metrics": metrics,
        "results": json.loads(row.results_json or "[]") if include_results else [],
        "error": metrics.get("error"),
        "created_at": row.created_at,
        "finished_at": row.finished_at,
    }


@router.get("/runs")
async def list_runs(set_id: str | None = None, limit: int = Query(default=100, ge=1, le=500)) -> dict:
    query = select(RouteEvaluationRun).order_by(RouteEvaluationRun.created_at.desc()).limit(limit)
    if set_id:
        query = query.where(RouteEvaluationRun.evaluation_set_id == set_id)
    async with get_session_factory()() as session:
        rows = list((await session.execute(query)).scalars())
    return {"items": [_run_item(row, include_results=False) for row in rows]}


@router.get("/runs/{run_id}")
async def get_run(run_id: str) -> dict:
    async with get_session_factory()() as session:
        row = await session.get(RouteEvaluationRun, run_id)
    if row is None:
        raise ApiError("not_found", message="评测运行不存在")
    return _run_item(row)


@router.get("/runs/{run_id}/metrics")
async def get_run_metrics(run_id: str) -> dict:
    async with get_session_factory()() as session:
        row = await session.get(RouteEvaluationRun, run_id)
    if row is None:
        raise ApiError("not_found", message="评测运行不存在")
    metrics = json.loads(row.metrics_json or "{}")
    return {"run_id": run_id, "status": row.status, "metrics": metrics, "error": metrics.get("error")}


@router.get("/versions")
async def list_versions() -> dict:
    async with get_session_factory()() as session:
        rows = list((await session.execute(select(RouterConfigVersion).order_by(RouterConfigVersion.version.desc()))).scalars())
    return {"items": [_version_item(row) for row in rows]}


@router.post("/versions", status_code=201)
async def create_version(
    body: VersionCreate,
    operator: str | None = None,
    user: dict | None = Depends(require_user),
) -> dict:
    snapshot = body.snapshot
    if snapshot is None:
        snapshot = get_runtime_settings().payload.model_dump(mode="json")
    if not isinstance(snapshot, dict):
        raise ApiError("validation_error", message="snapshot 必须是 JSON object")
    snapshot, _ = _validated_snapshot(snapshot)
    actor = _operator(user, body.operator or operator)
    row = await _append_version(
        snapshot,
        operator=actor,
        source=body.source or "manual",
    )
    return _version_item(row)


@router.get("/versions/{version_ref}")
async def get_version(version_ref: str) -> dict:
    async with get_session_factory()() as session:
        row = await _find_version(session, version_ref)
        return _version_item(row)


def _validated_snapshot(snapshot: dict[str, Any]) -> tuple[dict[str, Any], RuntimeSettingsPayload]:
    runtime = get_runtime_settings()
    base = runtime.payload.model_dump(mode="json")
    try:
        normalized = normalized_runtime_snapshot(snapshot, base)
        payload = RuntimeSettingsPayload.model_validate(normalized)
    except (ValueError, ValidationError) as exc:
        raise ApiError(
            "validation_error",
            message="配置快照无法应用",
            details={"reason": str(exc)},
        ) from exc
    complete = payload.model_dump(mode="json")
    # 规范字段以校验后的 payload 为准；原始快照中的未知审计字段（prompt/vector 等）保留。
    return deep_merge(snapshot, complete), payload


def _validated_payload(snapshot: dict[str, Any]) -> RuntimeSettingsPayload:
    return _validated_snapshot(snapshot)[1]


async def _apply_snapshot(snapshot: dict[str, Any]) -> RuntimeSettingsPayload:
    payload = _validated_payload(snapshot)
    return await get_runtime_settings().save(payload)


@router.post("/versions/{version_ref}/apply", status_code=201)
async def apply_version(
    version_ref: str,
    body: VersionAction | None = Body(default=None),
    operator: str | None = None,
    user: dict | None = Depends(require_user),
) -> dict:
    async with get_session_factory()() as session:
        target = await _find_version(session, version_ref)
        target_number = target.version
        snapshot = json.loads(target.snapshot_json or "{}")
    if not isinstance(snapshot, dict):
        raise ApiError("validation_error", message="目标版本快照不是 JSON object")
    saved = await _apply_snapshot(snapshot)
    applied_snapshot = saved.model_dump(mode="json")
    actor = _operator(user, (body.operator if body else None) or operator)
    row = await _append_version(
        applied_snapshot,
        operator=actor,
        source=f"apply:{target_number}",
    )
    result = _version_item(row)
    return {
        **result,
        "applied_version": target_number,
        "current": saved.model_dump(mode="json"),
    }


@router.post("/versions/{version_ref}/rollback", status_code=201)
async def rollback_version(
    version_ref: str,
    body: VersionAction | None = Body(default=None),
    operator: str | None = None,
    user: dict | None = Depends(require_user),
) -> dict:
    async with get_session_factory()() as session:
        target = await _find_version(session, version_ref)
        target_number = target.version
        snapshot = json.loads(target.snapshot_json or "{}")
    if not isinstance(snapshot, dict):
        raise ApiError("validation_error", message="目标版本快照不是 JSON object")
    saved = await _apply_snapshot(snapshot)
    rolled_back_snapshot = saved.model_dump(mode="json")
    actor = _operator(user, (body.operator if body else None) or operator)
    stop_rollout = body.stop_rollout if body is not None else True
    task = body.task if body is not None else None

    row = await _append_version(
        rolled_back_snapshot,
        operator=actor,
        source=f"rollback:{target_number}",
    )

    disabled = 0
    async with get_session_factory()() as session:
        if stop_rollout:
            rules = list((await session.execute(select(RouterRolloutRule))).scalars())
            for rule in rules:
                if task and rule.task != task:
                    continue
                rule.mode = "stable"
                rule.candidate_version = None
                rule.percentage = 0
                rule.updated_at = repo.utcnow_iso()
                disabled += 1
        await session.commit()
        result = _version_item(row)
    return {
        **result,
        "rolled_back_to": target_number,
        "rollout_rules_reset": disabled,
        "current": saved.model_dump(mode="json"),
    }


@router.get("/rollout")
async def get_rollout(task: str | None = None) -> dict:
    async with get_session_factory()() as session:
        query = select(RouterRolloutRule).order_by(RouterRolloutRule.task)
        if task:
            query = query.where(RouterRolloutRule.task == task)
        rows = list((await session.execute(query)).scalars())
    items = [
        {
            "id": row.id,
            "task": row.task,
            "mode": row.mode,
            "candidate_version": row.candidate_version,
            "percentage": row.percentage,
            "updated_at": row.updated_at,
        }
        for row in rows
    ]
    if task:
        if not items:
            return {"task": task, "mode": "stable", "candidate_version": None, "percentage": 0}
        return items[0]
    return {"items": items}


@router.post("/rollout")
async def set_rollout(body: RolloutRequest) -> dict:
    async with get_session_factory()() as session:
        if body.candidate_version is not None:
            await _find_version(session, body.candidate_version)
        result = await session.execute(select(RouterRolloutRule).where(RouterRolloutRule.task == body.task))
        row = result.scalar_one_or_none()
        if row is None:
            row = RouterRolloutRule(id=repo.new_id(), task=body.task)
            session.add(row)
        row.mode = body.mode
        if body.candidate_version is not None or body.mode == "stable" or "candidate_version" in body.model_fields_set:
            row.candidate_version = body.candidate_version
        row.percentage = 0 if body.mode == "stable" else body.percentage
        row.updated_at = repo.utcnow_iso()
        await session.commit()
        response = {
            "id": row.id,
            "task": body.task,
            "mode": row.mode,
            "percentage": row.percentage,
            "candidate_version": row.candidate_version,
            "updated_at": row.updated_at,
        }
    return response


@router.get("/shadow-logs")
async def list_shadow_logs(task: str | None = None, limit: int = Query(default=50, ge=1, le=500)) -> dict:
    query = select(RouterShadowLog).order_by(RouterShadowLog.created_at.desc()).limit(limit)
    if task:
        query = query.where(RouterShadowLog.task == task)
    async with get_session_factory()() as session:
        rows = list((await session.execute(query)).scalars())
    return {
        "items": [
            {
                "id": row.id,
                "task": row.task,
                "request_hash": row.request_hash,
                "candidate_version": row.candidate_version,
                "stable_result": json.loads(row.stable_result_json or "{}"),
                "candidate_result": json.loads(row.candidate_result_json or "{}"),
                "created_at": row.created_at,
            }
            for row in rows
        ]
    }
