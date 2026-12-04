"""向量层编排：黑名单命中 → 向量检索命中 → 返回标签；未命中或异常一律交回 d1router。
依赖：EmbeddingService（外部向量化）、VectorStore（真相源）、VectorIndex（检索）、Config。
关系：仅被 RouterService 调用；不依赖路由契约与数据库，返回 raw label 由调用方解释。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import random
import time
import uuid
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, AsyncIterator, Awaitable, Callable

import numpy as np

from app.config import Config
from app.infra.embedding import (
    EmbeddingCompatibilityError,
    EmbeddingMismatch,
    EmbeddingService,
    EmbeddingTooLong,
    model_key,
)
from app.infra.vector_index import IndexItem, Neighbor, VectorIndex
from app.infra.vector_store import VectorStore

logger = logging.getLogger(__name__)

# 在线测试显式声明租户范围，避免依赖 task 注册表里的全局 tenant
_TENANT_SCOPE: ContextVar[tuple[str, str] | None] = ContextVar(
    "vector_tenant_scope", default=None
)


@asynccontextmanager
async def tenant_scope(tenant: str, task: str) -> AsyncIterator[None]:
    """把 (tenant, task) 绑定到当前协程上下文；仅测试入口使用。"""
    token = _TENANT_SCOPE.set((tenant, task))
    try:
        yield
    finally:
        _TENANT_SCOPE.reset(token)


@dataclass(frozen=True)
class VectorHit:
    """向量层命中结果；source 区分黑名单旁路与向量检索。"""

    label: str
    task: str
    vector_id: str
    sim: float
    source: str  # "blacklist" | "vector"
    override: bool = False
    gap: float = 0.0
    sim_th: float = 0.0
    gap_th: float = 0.0
    embed_ms: int = 0
    ann_ms: int = 0
    total_ms: int = 0
    candidate_count: int = 0


class VectorLayer:
    """前置旁路：黑名单精确命中 + 向量近邻命中，保留 d1router 作为降级。"""

    def __init__(
        self,
        embed: EmbeddingService,
        store: VectorStore,
        index: VectorIndex,
        cfg: Config,
    ) -> None:
        self.embed = embed
        self.store = store
        self.index = index
        self.cfg = cfg
        # 路由向量独立使用 vector.embedding_model，不能复用知识入库/检索锚点。
        self.model = cfg.get("vector.embedding_model", "") or ""
        self.dim = int(getattr(index, "dim", cfg.get_int("vector.dim", 768)))
        self.compatibility_error: EmbeddingCompatibilityError | None = None
        self._vector_model_counts: dict[str, int] = {}
        self._vector_dim_counts: dict[int, int] = {}
        self.query_k = cfg.get_int("vector.query_k", 10)
        self._override_ids: dict[tuple[str, str], set[str]] = {}
        self._task_ids: dict[tuple[str, str], int] = {}
        self._recheck_fn: Callable[[str, str], Awaitable[str | None]] | None = None
        self._recheck_tasks: set[asyncio.Task[Any]] = set()
        self._last_observe: dict[str, float] = {}
        self._recent_stats: dict[str, Any] = {}
        # 每次 route 的 stats 绑定到当前 asyncio 上下文，避免并发请求互相覆盖。
        self._stats_ctx: ContextVar[dict[str, Any] | None] = ContextVar(
            f"vector_route_stats_{id(self)}", default=None
        )

    @property
    def _last_stats(self) -> dict[str, Any]:
        current = self._stats_ctx.get()
        return current if current is not None else self._recent_stats

    @_last_stats.setter
    def _last_stats(self, value: dict[str, Any]) -> None:
        self._recent_stats = value
        self._stats_ctx.set(value)

    def bind_recheck(
        self, fn: Callable[[str, str], Awaitable[str | None]]
    ) -> None:
        """注入兜底模型复核函数（state, hint）→ label；向量层不依赖路由契约。"""
        self._recheck_fn = fn

    def assert_embedding(self, vector: list[float], model: str) -> None:
        """入库/查询断言：模型与维度必须与配置一致，不符直接报错。"""
        if model_key(model) != model_key(self.model):
            raise EmbeddingMismatch(f"embedding 模型不符：期望 {self.model}，实际 {model}")
        if len(vector) != self.dim:
            raise EmbeddingMismatch(
                f"dimension mismatch：期望 {self.dim}，实际 {len(vector)}"
            )

    def assert_writable(self) -> None:
        """旧空间不兼容时禁止继续写入新向量。"""
        if self.compatibility_error is not None:
            raise self.compatibility_error

    def compatibility_status(self) -> dict[str, Any]:
        error = self.compatibility_error
        emb_items = self.store.iter_items()
        return {
            "compatible": error is None,
            "model": self.model,
            "dim": self.dim,
            "stored_models": self._vector_model_counts,
            "stored_dim_counts": self._vector_dim_counts,
            "sample_count": len(emb_items),
            "reembed_implemented": True,
            "resumable_reembed": False,
            "error": str(error) if error else None,
            "details": error.details if error else {},
        }

    async def route_reembed(
        self,
        embedding_model: str | None = None,
        *,
        progress_callback: Callable[[dict[str, Any]], Any] | None = None,
    ) -> dict[str, Any]:
        """路由样本全量重嵌：用新 embedding 模型重新向量化所有样本，原子替换 emb_index.json。

        失败时保留旧向量，不破坏现有路由。完成后需手动 ensure_index 重建 ANN 索引。
        """
        target_model = embedding_model or self.model
        expected_dim = await self.embed.query_dim(target_model)

        items = self.store.iter_items()
        total = len(items)
        if total == 0:
            return {"status": "skipped", "reason": "no_samples", "total": 0}

        progress = {
            "job": "route_sample_reembed",
            "target_model": target_model,
            "expected_dim": expected_dim,
            "total": total,
            "processed": 0,
            "status": "running",
        }
        if progress_callback:
            await self._emit_progress(progress_callback, progress)

        new_items: list[dict[str, Any]] = []
        errors: list[str] = []
        for idx, item in enumerate(items):
            text = str(item.get("text") or item.get("query") or "")
            if not text:
                errors.append(f"item_{idx}: missing text")
                continue
            try:
                vector = await self.embed.embed_sample(text, model=target_model)
                if len(vector) != expected_dim:
                    errors.append(f"item_{idx}: dim mismatch expected={expected_dim} got={len(vector)}")
                    continue
                new_item = dict(item)
                new_item["vector"] = [float(v) for v in vector]
                new_item["embedding_model"] = target_model
                new_item["embedding_dim"] = expected_dim
                new_items.append(new_item)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"item_{idx}: {type(exc).__name__}: {exc}")
            progress["processed"] = idx + 1
            if progress_callback and (idx + 1) % 10 == 0:
                await self._emit_progress(progress_callback, progress)

        # 原子替换 emb_index.json
        self.store._emb = new_items
        self.store._write_emb()

        # 重建 ANN 索引
        await self.ensure_index()

        progress["status"] = "completed"
        progress["errors"] = errors
        progress["success_count"] = len(new_items)
        if progress_callback:
            await self._emit_progress(progress_callback, progress)

        return {
            "status": "completed",
            "target_model": target_model,
            "total": total,
            "success": len(new_items),
            "errors": errors,
        }

    @staticmethod
    async def _emit_progress(cb: Callable[[dict[str, Any]], Any], payload: dict[str, Any]) -> None:
        result = cb(payload)
        if hasattr(result, "__await__"):
            await result

    async def embed_for_index(self, text: str) -> list[float]:
        """入库向量化：不加检索前缀，写入前完成模型/维度断言。"""
        self.assert_writable()
        vector = await self.embed.embed_sample(text, model=self.model)
        self.assert_embedding(vector, self.model)
        return [float(value) for value in vector]

    async def ensure_index(self) -> None:
        """从 JSON 真相源全量重建索引（ANN 缓存可丢弃，故直接重建）。"""
        items_by_id: dict[str, IndexItem] = {}
        override_ids: dict[tuple[str, str], set[str]] = {}
        tasks = set(self.store.task_names())

        raw_items: list[tuple[dict[str, Any], bool]] = []
        for raw in self.store.iter_items():
            tasks.add(str(raw.get("task", "")))
            if str(raw.get("status", "active")) != "active":
                continue  # quarantined/tombstone 不进入命中候选
            raw_items.append((raw, False))

        for task in sorted(name for name in tasks if name):
            for raw in self.store.list_overrides(task):
                if str(raw.get("status", "active")) == "active":
                    raw_items.append((raw, True))

        # 模型/维度不一致时不允许“跳过坏行后继续检索其余向量”：那会形成部分空间。
        model_counts: dict[str, int] = {}
        dim_counts: dict[int, int] = {}
        unlabelled = 0
        for raw, _is_override in raw_items:
            vector = _decode_vector(raw["vector"]) if raw.get("vector") else np.asarray([])
            if vector.size == 0:
                continue
            dim_counts[int(vector.size)] = dim_counts.get(int(vector.size), 0) + 1
            stored_model = raw.get("embedding_model")
            if stored_model:
                model_counts[str(stored_model)] = model_counts.get(str(stored_model), 0) + 1
            else:
                unlabelled += 1
        self._vector_model_counts = model_counts
        self._vector_dim_counts = dim_counts
        incompatible_models = sorted(
            name for name in model_counts
            if self.model and model_key(name) != model_key(self.model)
        )
        # 未标记的旧样本按维度兼容存量处理；已知模型之间或与当前模型不一致才阻断。
        incompatible = (
            incompatible_models
            or len({model_key(name) for name in model_counts}) > 1
            or len(dim_counts) > 1
            or any(dim != self.dim for dim in dim_counts)
        )
        self.compatibility_error = None
        if incompatible:
            details = {
                "scope": "router_vector",
                "expected_model": self.model,
                "expected_dim": self.dim,
                "stored_models": model_counts,
                "unlabelled_vectors": unlabelled,
                "stored_dims": dim_counts,
                "active_vectors": len(raw_items),
                "reembed_implemented": False,
            }
            self.compatibility_error = EmbeddingCompatibilityError(
                "路由向量存在模型或维度不兼容；向量检索/回写已停用，"
                "请保留旧索引并完成专用重嵌/经确认后重建，禁止混合 top-k",
                details=details,
            )
            # 建立空索引，避免旧内存索引仍保留可命中的候选。
            self.index.build([], {})
            self._task_ids = {}
            self._override_ids = {}
            logger.error("vector_space_incompatible", extra={"event": "vector_space_incompatible", **details})
            return

        for raw, is_override in raw_items:
            try:
                item = self._to_item(
                    raw,
                    source="override" if is_override else None,
                    protected=True if is_override else None,
                )
            except (KeyError, TypeError, ValueError) as exc:
                logger.warning(
                    "vector_item_skipped",
                    extra={"event": "vector_item_skipped", "error_type": type(exc).__name__},
                )
                continue
            items_by_id[item.id] = item
            if item.source == "override":
                override_ids.setdefault((item.tenant, item.task), set()).add(item.id)

        items = list(items_by_id.values())
        task_ids = {
            key: position
            for position, key in enumerate(
                sorted({(it.tenant, it.task) for it in items})
            )
        }
        self.index.build(items, task_ids)
        self._task_ids = task_ids
        self._override_ids = override_ids

    async def maybe_writeback(
        self,
        state: str,
        base: dict[str, Any],
        generative: str | None,
        task: str,
        tenant: str | None = None,
    ) -> None:
        """静默信任双门：可信判定直接 active 入库，按来源抽查由后台复核。"""
        try:
            task_cfg = self.store.get_task(task)
            if task_cfg is None or not task_cfg.enabled:
                return
            self.assert_writable()
            effective_tenant = tenant or task_cfg.tenant

            text_hash = hashlib.sha256(state.encode("utf-8")).hexdigest()
            if self.store.is_tombstoned(text_hash):
                return  # 人工永久删除的文本不再复活

            classified = self._classify(base, generative, task)
            if classified is None:
                return
            label, source, protected = classified

            existing = self.store.get_by_hash(
                text_hash, tenant=effective_tenant, task=task
            )
            if existing is not None:
                if str(existing.get("label")) == label:
                    return  # 幂等短路（仅同一 tenant+task 内）
                # 同文本不同标签：新样本生效，旧样本保留历史
                self.store.supersede(str(existing["id"]), label, source)
                await self.ensure_index()
                return

            vector = await self.embed_for_index(state)

            probabilities = base.get("probabilities") or {}
            top1 = max(probabilities.values(), default=float(base.get("confidence") or 0.0))
            easy_floor = float(self.store.param("vector.easy_floor", task))
            weight = (
                float(self.store.param("vector.weight.hard", task))
                if top1 < easy_floor
                else float(self.store.param("vector.weight.easy", task))
            )
            item = {
                "id": uuid.uuid4().hex,
                "tenant": effective_tenant,
                "task": task,
                "text": state,
                "text_hash": text_hash,
                "label": label,
                "vector": _encode_vector(vector),
                "embedding_model": self.model,
                "protected": protected,
                "source": source,
                "status": "active",
                "weight": weight,
            }
            self.store.append(item, status="active")
            index_item = IndexItem(
                id=item["id"],
                tenant=effective_tenant,
                task=task,
                label=label,
                vector=vector,
                protected=protected,
                source=source,
            )
            task_key = (effective_tenant, task)
            self.index.add([index_item], {task_key: self._ensure_task_id(effective_tenant, task)})
            if protected:
                self._override_ids.setdefault(task_key, set()).add(item["id"])
            evicted = self.store.prune(task)
            if evicted:
                self.index.remove(evicted)
            self._schedule_recheck(item)
        except EmbeddingTooLong:
            logger.info(
                "vector_sample_too_long",
                extra={"event": "vector_sample_too_long", "task": task},
            )
        except EmbeddingMismatch as exc:
            # 维度/模型不符必须显式报错，禁止静默写坏索引
            logger.error(
                "vector_embed_mismatch",
                extra={"event": "vector_embed_mismatch", "task": task, "error": str(exc)},
            )
            raise
        except Exception as exc:  # noqa: BLE001 - 回写失败不能影响主请求
            logger.warning(
                "vector_writeback_failed",
                extra={"event": "vector_writeback_failed", "error_type": type(exc).__name__},
            )

    async def writeback(
        self,
        state: str,
        label: str,
        probabilities: dict[str, float],
        task: str,
        tenant: str | None = None,
    ) -> None:
        """兼容旧调用签名：按 d1router 单路结果走双门判定。"""
        await self.maybe_writeback(
            state,
            {"intent": label, "confidence": 0.0, "probabilities": probabilities},
            None,
            task,
            tenant,
        )

    def writeback_reason(
        self,
        state: str,
        base: dict[str, Any],
        generative: str | None,
        task: str,
        tenant: str | None = None,
    ) -> str:
        """同步预判回写结果，供 route_log 记录未回写原因（不做向量化）。"""
        try:
            task_cfg = self.store.get_task(task)
            if task_cfg is None or not task_cfg.enabled:
                return "disabled"
            if self.compatibility_error is not None:
                return "disabled"
            if not self.cfg.get_bool("vector.writeback_enabled", True):
                return "disabled"
            if base.get("fallback"):
                return "disabled"
            text_hash = hashlib.sha256(state.encode("utf-8")).hexdigest()
            if self.store.is_tombstoned(text_hash):
                return "tombstoned"
            classified = self._classify(base, generative, task)
            if classified is None:
                return "gap_low"
            label = classified[0]
            existing = self.store.get_by_hash(
                text_hash, tenant=effective_tenant, task=task
            )
            if existing is not None and str(existing.get("label")) == label:
                return "exists"
            return "scheduled"
        except Exception:  # noqa: BLE001 - 仅用于日志，失败不影响主链路
            return "disabled"

    def _classify(
        self, base: dict[str, Any], generative: str | None, task: str
    ) -> tuple[str, str, bool] | None:
        """信任链；返回 (label, source, protected)，None 表示噪声不入库。"""
        intent = str(base.get("intent", ""))
        probabilities = base.get("probabilities") or {}
        ordered = sorted(probabilities.values(), reverse=True)
        top1 = ordered[0] if ordered else float(base.get("confidence") or 0.0)
        top2 = ordered[1] if len(ordered) > 1 else 0.0
        conf_high = float(self.store.param("vector.conf_high", task))
        near_tie_gap = float(self.store.param("vector.near_tie_gap", task))
        near_tie_top2 = float(self.store.param("vector.near_tie_top2", task))

        if generative:
            if generative != intent:
                return generative, "generative_override", True
            return generative, "fallback_confirmed", False
        if top1 >= conf_high:
            return intent, "d1_high", False
        if (top1 - top2) < near_tie_gap and top2 >= near_tie_top2:
            return intent, "low_margin", False
        return None

    def _schedule_recheck(self, item: dict[str, Any]) -> None:
        """按 source 抽查率异步复核；不 await，不阻塞主请求。"""
        source = str(item.get("source", ""))
        task = str(item.get("task", ""))
        rate = float(self.store.param(f"vector.recheck_rate.{source}", task) or 0.0)
        if rate <= 0 or random.random() >= min(max(rate, 0.0), 1.0):
            return
        try:
            task = asyncio.create_task(self._silent_recheck(item))
        except RuntimeError:
            return
        self._recheck_tasks.add(task)
        task.add_done_callback(self._recheck_tasks.discard)

    async def _silent_recheck(self, item: dict[str, Any]) -> None:
        """后台调兜底模型复核：一致累计确认，达阈值升 protected；不一致隔离。"""
        try:
            if self._recheck_fn is None:
                return
            label = await self._recheck_fn(str(item.get("text", "")), str(item.get("label", "")))
            if not label:
                return
            sample_id = str(item["id"])
            if label == item.get("label"):
                updated = self.store.bump_confirmations(sample_id)
                threshold = int(self.store.param("vector.promote_confirmations", str(item["task"])))
                if updated is not None and int(updated.get("confirmations", 0)) >= threshold:
                    self.store.promote(sample_id)
                    self._override_ids.setdefault(self._scope_key(item), set()).add(sample_id)
                return
            self.store.record_mismatch(sample_id)
            self.store.quarantine(
                sample_id, f"auto_recheck: {item.get('label')}→{label}", label
            )
            self.index.remove([sample_id])
            self._override_ids.get(self._scope_key(item), set()).discard(sample_id)
            logger.info(
                "vector_sample_quarantined",
                extra={"event": "vector_sample_quarantined", "reason": "auto_recheck"},
            )
        except Exception as exc:  # noqa: BLE001 - 复核失败不影响线上
            logger.warning(
                "vector_recheck_failed",
                extra={"event": "vector_recheck_failed", "error_type": type(exc).__name__},
            )

    def check_observation(self, task: str) -> list[str]:
        """观察期内低一致率样本隔离；由命中时惰性触发或定时任务调用。"""
        observe_days = int(self.store.param("vector.observe_days", task))
        consistency_floor = float(self.store.param("vector.consistency_floor", task))
        min_hits = int(self.store.param("vector.min_hits_for_check", task))
        quarantined: list[str] = []
        for item in self.store.iter_items(task=task):
            if item.get("status") != "active" or item.get("protected"):
                continue
            active_days = int(item.get("active_days", 0) or 0)
            hit_count = int(item.get("hit_count", 0) or 0)
            consistency = float(item.get("consistency", 1.0) or 0.0)
            if (
                active_days < observe_days
                and hit_count >= min_hits
                and consistency < consistency_floor
            ):
                self.store.quarantine(str(item["id"]), "low_consistency")
                quarantined.append(str(item["id"]))
        if quarantined:
            self.index.remove(quarantined)
            logger.info(
                "vector_samples_quarantined",
                extra={"event": "vector_samples_quarantined", "count": len(quarantined)},
            )
        return quarantined

    def _maybe_observe(self, task: str) -> None:
        """命中时惰性触发观察期检查，每 task 每小时最多一次。"""
        now = time.monotonic()
        if now - self._last_observe.get(task, 0.0) < 3600:
            return
        self._last_observe[task] = now
        try:
            self.check_observation(task)
        except Exception:  # noqa: BLE001
            logger.warning("vector_observe_failed", extra={"event": "vector_observe_failed"})

    def last_stats(self) -> dict[str, Any]:
        """当前上下文本次 route 的 stats；无上下文时返回最近全局快照。"""
        return dict(self._last_stats)

    async def route(
        self, state: str, task: str, tenant: str | None = None
    ) -> VectorHit | None:
        """尝试黑名单/向量命中；任何失败返回 None，由调用方降级 d1router。"""
        started = time.perf_counter()
        self._last_stats = {}
        try:
            task_cfg = self.store.get_task(task)
            if task_cfg is None or not task_cfg.enabled:
                return None
            if self.compatibility_error is not None:
                self._last_stats = {
                    "task": task,
                    "error": "EmbeddingCompatibilityError",
                    "miss_reason": "embedding_space_incompatible",
                    "candidate_count": 0,
                    "total_ms": int((time.perf_counter() - started) * 1000),
                }
                return None
            host = _TENANT_SCOPE.get()
            if tenant is None and host is not None and host[1] == task:
                tenant = host[0]
            effective_tenant = tenant or task_cfg.tenant

            normalized = self.normalize(state)
            if not normalized:
                return None

            blacklisted = self.store.blacklist_get(
                normalized, tenant=effective_tenant, task=task
            )
            if blacklisted is not None:
                self._last_stats = {
                    "tenant": effective_tenant,
                    "task": task,
                    "candidate_count": 0,
                    "embed_ms": 0,
                    "ann_ms": 0,
                    "total_ms": int((time.perf_counter() - started) * 1000),
                }
                return VectorHit(
                    label=blacklisted.label,
                    task=task,
                    vector_id="",
                    sim=1.0,
                    source="blacklist",
                    total_ms=int((time.perf_counter() - started) * 1000),
                )

            embed_started = time.perf_counter()
            try:
                query_vector = await self.embed.embed_query(state, model=self.model)
            except EmbeddingTooLong:
                logger.info(
                    "vector_query_too_long",
                    extra={"event": "vector_query_too_long", "task": task},
                )
                return None
            embed_ms = int((time.perf_counter() - embed_started) * 1000)
            self.assert_embedding(query_vector, self.model)

            ann_started = time.perf_counter()
            neighbors = self.index.query(query_vector, effective_tenant, task, self.query_k)
            ann_ms = int((time.perf_counter() - ann_started) * 1000)
            total_ms = int((time.perf_counter() - started) * 1000)
            top_sim = neighbors[0].sim if neighbors else 0.0
            gap = (neighbors[0].sim - neighbors[1].sim) if len(neighbors) > 1 else 0.0
            sim_th = self.store.sim_th(task)
            gap_th = self.store.gap_th(task)
            self._last_stats = {
                "tenant": effective_tenant,
                "task": task,
                "candidate_count": len(neighbors),
                "embed_ms": embed_ms,
                "ann_ms": ann_ms,
                "total_ms": total_ms,
                "top_sim": top_sim,
                "gap": gap,
                "sim_th": sim_th,
                "gap_th": gap_th,
                "miss_reason": "",
            }

            if not neighbors:
                self._last_stats["miss_reason"] = "no_candidate"
                return None

            best = self._best(neighbors, effective_tenant, task)
            if best is None:
                self._last_stats["miss_reason"] = "no_candidate"
                return None

            if len(neighbors) == 1:
                # 单候选无 top2，gap 不可信：改用 sim_th + 安全余量判定，避免冷态 task 永远 miss
                margin = float(self.store.param("vector.single_hit_margin", task) or 0.0)
                if best.sim < sim_th + margin:
                    self._last_stats["miss_reason"] = "single_candidate_below_margin"
                    return None
                # 单候选不写入滑窗，避免 gap=0 污染自适应阈值分布
            else:
                # 记录本次检索分布，驱动 §6 滑窗自适应阈值
                self.store.record_window(task, top_sim, gap)
                sim_th = self.store.sim_th(task)
                gap_th = self.store.gap_th(task)
                self._last_stats.update(sim_th=sim_th, gap_th=gap_th)
                if best.sim < sim_th:
                    self._last_stats["miss_reason"] = "below_sim"
                    return None
                if gap < gap_th:
                    self._last_stats["miss_reason"] = "below_gap"
                    return None
            self.store.bump_hit([best.id])  # 命中计数用于价值淘汰与观察期质检
            self._maybe_observe(task)
            return VectorHit(
                label=best.label,
                task=task,
                vector_id=best.id,
                sim=best.sim,
                source="vector",
                override=best.id in self._override_ids.get((effective_tenant, task), set()),
                gap=gap,
                sim_th=sim_th,
                gap_th=gap_th,
                embed_ms=embed_ms,
                ann_ms=ann_ms,
                total_ms=total_ms,
                candidate_count=len(neighbors),
            )
        except Exception as exc:  # noqa: BLE001 - 向量层异常必须静默降级
            # 记录异常类型供 route_log 落 vector_error，避免静默降级在监控里不可见
            self._last_stats = {
                "task": task,
                "error": type(exc).__name__,
                "candidate_count": 0,
                "total_ms": int((time.perf_counter() - started) * 1000),
            }
            logger.warning(
                "vector_route_failed",
                extra={"event": "vector_route_failed", "error_type": type(exc).__name__},
            )
            return None

    async def record_route(self, entry: dict[str, Any]) -> None:
        """把单次路由决策写入 route_log；失败只记日志，不影响调用方。"""
        try:
            await self.store.record_route(entry)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "vector_route_log_failed",
                extra={"event": "vector_route_log_failed", "error_type": type(exc).__name__},
            )

    @staticmethod
    def normalize(text: str) -> str:
        """黑名单精确匹配前统一大小写与空白。"""
        return " ".join((text or "").lower().split())

    def _best(
        self, neighbors: list[Neighbor], tenant: str, task: str
    ) -> Neighbor | None:
        """override 样本优先级最高：命中候选中有 protected 样本就选它。"""
        override_ids = self._override_ids.get((tenant, task), set())
        for neighbor in neighbors:
            if neighbor.id in override_ids:
                return neighbor
        return neighbors[0] if neighbors else None

    @staticmethod
    def _gap(neighbors: list[Neighbor]) -> float:
        """gap = top1 − top2；只有一个邻居时用 top1 自身作为 gap。"""
        if not neighbors:
            return 0.0
        return neighbors[0].sim - neighbors[1].sim if len(neighbors) > 1 else neighbors[0].sim

    @staticmethod
    def _to_item(
        raw: dict[str, Any], *, source: str | None = None, protected: bool | None = None
    ) -> IndexItem:
        return IndexItem(
            id=str(raw["id"]),
            tenant=str(raw.get("tenant", "default")),
            task=str(raw["task"]),
            label=str(raw["label"]),
            vector=_decode_vector(raw["vector"]),
            protected=bool(raw.get("protected", False)) if protected is None else protected,
            source=source or str(raw.get("source", "auto")),
        )

    @staticmethod
    def _scope_key(item: dict[str, Any]) -> tuple[str, str]:
        return (str(item.get("tenant", "default")), str(item.get("task", "")))

    def _ensure_task_id(self, tenant: str, task: str) -> int:
        """为运行期新增 (tenant, task) 分配稳定整数 id，复用 ensure_index 建立的映射。"""
        key = (tenant, task)
        existing = self._task_ids.get(key)
        if existing is not None:
            return existing
        new_id = max(self._task_ids.values(), default=-1) + 1
        self._task_ids[key] = new_id
        return new_id


def _encode_vector(vector: Any) -> str:
    """base64(float32 LE) 落盘：跨后端无损，体积约为 JSON 浮点数组的一半。"""
    arr = np.asarray(vector, dtype="<f4").reshape(-1)
    return base64.b64encode(arr.tobytes()).decode("ascii")


def _decode_vector(value: Any) -> np.ndarray:
    """兼容 list 与 base64(float32 LE) 两种存法，统一返回 float32 向量。"""
    if isinstance(value, (list, tuple)):
        return np.asarray(value, dtype=np.float32)
    if isinstance(value, str):
        raw = base64.b64decode(value.encode("ascii"))
        return np.frombuffer(raw, dtype="<f4")
    raise TypeError("vector 必须是 list[float] 或 base64(float32) 字符串")
