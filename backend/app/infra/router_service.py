"""路由服务：决策式意图识别 + 低置信生成式兜底。

对外的 `POST /api/router/route` 与通用对话共用同一套策略：
- 向量层命中 → 直接返回；
- 决策模型（三层第二阶段）识别意图 + 置信度；
- 低置信 / 失败 → 由兜底生成式模型（三层第三阶段）重新分类；
- 兜底也失败 → 保留决策层结果（失败时为安全默认 chat）。

三层模型均由运行时 settings 锚点绑定（decision / router / embedding），
不做任何模型名硬编码。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel

from app.config import get_config
from app.db import repo
from app.infra import intent_router
from app.infra.model_gateway import ModelGateway
from app.infra.model_types import Message
from app.infra.vector_layer import VectorHit, VectorLayer
from app.runtime_settings import RuntimeSettings, get_runtime_settings
from app.schemas.router import IntentLabel, RouteResult
from app.schemas.settings import RouterSettings

logger = logging.getLogger(__name__)

_GENERATIVE_SYSTEM_PROMPT = (
    "你是意图复核器，只复核轻量路由的初判，不回答用户问题。\n"
    "输入会给出用户原文、轻量路由初判和候选概率；请优先维持初判，只有证据明确时才改判。\n"
    "只输出一个 JSON 对象：{\"intent\": \"<类别>\"}，不要输出解释或代码围栏。\n"
    "类别与含义："
    + "；".join(f"{key}={text}" for key, text in intent_router.INTENT_CRITERIA.items())
)


class _GenerativeIntent(BaseModel):
    intent: IntentLabel


# 兜底只做短复核：复用初判与概率，压低上下文/输出，避免重新分类带来的性能浪费
_FALLBACK_OPTIONS = {"num_ctx": 4096, "num_predict": 32, "temperature": 0.0}
_STATE_CHAR_LIMIT = 4000


class RouterService:
    """组合决策模型与生成式兜底的路由服务（完全配置驱动，无硬编码）。"""

    def __init__(
        self,
        gateway: ModelGateway,
        settings_getter: Callable[[], RuntimeSettings] | None = None,
        vector_layer: VectorLayer | None = None,
    ) -> None:
        self.gateway = gateway
        self._get_settings = settings_getter or get_runtime_settings
        # 向量层为可选前置旁路；未注入时行为与改造前完全一致
        self.vector_layer = vector_layer
        cfg = get_config()
        self._default_task = cfg.get("vector.default_task", "general_chat") or "general_chat"
        self._writeback_tasks: set[asyncio.Task[Any]] = set()
        self._log_tasks: set[asyncio.Task[Any]] = set()
        if vector_layer is not None and hasattr(vector_layer, "bind_recheck"):
            vector_layer.bind_recheck(self.review_sample)

    async def route(
        self,
        state: str,
        *,
        include_trace: bool = True,
        task: str | None = None,
        tenant: str | None = None,
        allow_writeback: bool = True,
        _skip_rollout: bool = False,
        _config_snapshot: dict[str, Any] | None = None,
        _record_log: bool = True,
    ) -> RouteResult:
        started = time.perf_counter()
        effective_task = task or self._default_task
        effective_tenant = tenant or self._task_tenant(effective_task)
        runtime = self._get_settings()
        settings = runtime.router
        rollout_mode, rollout_rule = ("stable", None) if _skip_rollout else await self._rollout_mode(effective_task, state)
        candidate_snapshot = _config_snapshot
        if candidate_snapshot is None and rollout_mode in {"shadow", "candidate"}:
            candidate_snapshot = await self._candidate_snapshot(rollout_rule)
        active_snapshot = candidate_snapshot if _config_snapshot is not None or rollout_mode == "candidate" else None
        effective_mode = rollout_mode
        if rollout_mode == "candidate" and active_snapshot is None:
            # 候选版本缺失/损坏时按 stable 完整执行，不能误禁正常写回。
            effective_mode = "stable"
        if active_snapshot is not None:
            try:
                settings = self._candidate_settings(active_snapshot, runtime)
            except Exception:  # noqa: BLE001 - 非法候选配置不得影响线上 stable
                logger.warning("router_candidate_settings_invalid_fallback_stable", exc_info=True)
                active_snapshot = None
                if effective_mode == "candidate":
                    effective_mode = "stable"
                settings = runtime.router
        writeback_allowed = allow_writeback and effective_mode != "candidate"
        from app.infra.gateway.context import get_current_context

        call_ctx = get_current_context()
        api_key_id = getattr(call_ctx, "api_key_id", None)
        request_id = getattr(call_ctx, "request_id", None)
        trace: list[dict[str, Any]] = []

        hit, vector_stats = await self._vector_route(
            state, trace if include_trace else None, effective_task, effective_tenant
        )
        if hit is not None:
            result = RouteResult(
                intent=hit.label,
                confidence=min(max(hit.sim, 0.0), 1.0),
                probabilities={},
                fallback=False,
                source=hit.source,  # type: ignore[arg-type] - 取值限定在 vector/blacklist
                model=hit.source,
                low_confidence=False,
                elapsed_ms=int((time.perf_counter() - started) * 1000),
                trace=trace,
                vector_hit=hit.source == "vector",
                vector_id=hit.vector_id or None,
            )
            if rollout_mode == "shadow":
                await self._run_shadow(
                    state, effective_task, effective_tenant, rollout_rule,
                    candidate_snapshot, result,
                )
            return self._finalize(
                state,
                result,
                stage=hit.source,
                hit=hit.source == "vector",
                top_sim=hit.sim,
                gap=hit.gap,
                sim_th=hit.sim_th,
                gap_th=hit.gap_th,
                task=effective_task,
                tenant=effective_tenant,
                api_key_id=api_key_id,
                request_id=request_id,
                record_log=_record_log,
                candidate_count=hit.candidate_count,
                writeback_reason="vector_hit",
            )

        # ---- 三层第二阶段：决策式意图识别（完全配置驱动）----
        decision_model_name = self._decision_model(active_snapshot)
        task_config = self._task_config(effective_task)
        fallback_label = getattr(task_config, "fallback_label", None) if task_config else None
        if not decision_model_name:
            # 决策锚点未配置 → 安全默认（task 可指定 fallback_label）
            base = intent_router.safe_default(fallback_label)
            trace.append({
                "stage": "decision",
                "status": "skipped",
                "model": "",
                "reason": "decision_anchor_not_configured",
                "elapsed_ms": 0,
            })
        else:
            base, decision_model_name = await self._decision_route(
                state, include_trace, trace, active_snapshot,
                task_config=task_config,
            )
        decision_gap = self._probability_gap(base.get("probabilities") or {})
        low_confidence = base["confidence"] < settings.fallback_threshold
        triggered = settings.fallback_enabled and (base["fallback"] or low_confidence)
        writeback_scheduled = False
        writeback_reason = "disabled"
        route_tokens = 0
        candidate_count = int(vector_stats.get("candidate_count", 0))

        if include_trace:
            trace.append(self._policy_step(settings, base, low_confidence, triggered))

        if triggered:
            intent, generative_tokens = await self._generative_route(
                state, base, settings, trace if include_trace else None, active_snapshot
            )
            route_tokens += generative_tokens
            if intent is not None:
                if writeback_allowed:
                    writeback_scheduled, writeback_reason = self._schedule_writeback(
                        state, base, intent if isinstance(intent, str) else intent.value,
                    effective_task, effective_tenant,
                    )
                else:
                    writeback_scheduled, writeback_reason = False, "disabled"
                logger.info(
                    "router_generative_fallback %s",
                    json.dumps(
                        {
                            "intent": intent.value,
                            "model": self._router_model(active_snapshot),
                            "router_confidence": base["confidence"],
                            "threshold": settings.fallback_threshold,
                        },
                        ensure_ascii=False,
                    ),
                    extra={"event": "router_generative_fallback", "model": self._router_model(active_snapshot)},
                )
                result = RouteResult(
                    intent=intent if isinstance(intent, str) else intent.value,
                    confidence=base["confidence"],
                    probabilities=base["probabilities"],
                    fallback=False,
                    source="generative",
                    model=self._router_model(active_snapshot),
                    low_confidence=True,
                    elapsed_ms=int((time.perf_counter() - started) * 1000),
                    trace=trace,
                )
                if rollout_mode == "shadow":
                    await self._run_shadow(
                        state, effective_task, effective_tenant, rollout_rule,
                        candidate_snapshot, result,
                    )
                return self._finalize(
                    state,
                    result,
                    stage="generative",
                    d1router_gap=decision_gap,
                    task=effective_task,
                    tenant=effective_tenant,
                    api_key_id=api_key_id,
                    request_id=request_id,
                    tokens=route_tokens,
                    record_log=_record_log,
                    writeback=writeback_scheduled,
                    writeback_reason=writeback_reason,
                    candidate_count=candidate_count,
                    top_sim=float(vector_stats.get("top_sim", 0.0)),
                    gap=float(vector_stats.get("gap", 0.0)),
                    sim_th=float(vector_stats.get("sim_th", 0.0)),
                    gap_th=float(vector_stats.get("gap_th", 0.0)),
                    vector_error=str(vector_stats.get("error", "")),
                )
        elif include_trace:
            trace.append(
                {
                    "stage": "generative_fallback",
                    "status": "skipped",
                    "model": self._router_model(active_snapshot),
                    "reason": "disabled" if not settings.fallback_enabled else "confidence_ok",
                }
            )

        if not triggered:
            if writeback_allowed:
                writeback_scheduled, writeback_reason = self._schedule_writeback(
                    state, base, None, effective_task, effective_tenant
                )
            else:
                writeback_scheduled, writeback_reason = False, "disabled"

        result = RouteResult(
            intent=str(base["intent"]),
            confidence=base["confidence"],
            probabilities=base["probabilities"],
            fallback=base["fallback"],
            source="decision",
            model=decision_model_name,
            low_confidence=low_confidence,
            elapsed_ms=int((time.perf_counter() - started) * 1000),
            trace=trace,
        )
        if rollout_mode == "shadow":
            await self._run_shadow(
                state, effective_task, effective_tenant, rollout_rule,
                candidate_snapshot, result,
            )
        return self._finalize(
            state,
            result,
            stage="decision",
            d1router_gap=decision_gap,
            writeback=writeback_scheduled,
            writeback_reason=writeback_reason,
            task=effective_task,
            tenant=effective_tenant,
            api_key_id=api_key_id,
            request_id=request_id,
            tokens=route_tokens,
            record_log=_record_log,
            candidate_count=candidate_count,
            top_sim=float(vector_stats.get("top_sim", 0.0)),
            gap=float(vector_stats.get("gap", 0.0)),
            sim_th=float(vector_stats.get("sim_th", 0.0)),
            gap_th=float(vector_stats.get("gap_th", 0.0)),
            vector_error=str(vector_stats.get("error", "")),
        )

    # ---- 三层核心：决策模型 ----

    async def _decision_route(
        self,
        state: str,
        include_trace: bool,
        trace: list[dict[str, Any]] | None,
        snapshot: dict[str, Any] | None = None,
        *,
        task_config: Any = None,
    ) -> tuple[dict[str, Any], str]:
        """三层第二阶段：决策式意图识别（Gateway 统一链路）。

        通过 ModelGateway.decision() 执行：Ollama systemone 优先 → chat JSON 降级。
        所有调用都经过 Lane 排队、熔断与 model_call_log，不再旁路直连 Provider。
        task_config 提供 label_set/label_descriptions/fallback_label 来扩展内置八类。
        """
        decision_key = self._decision_model(snapshot)

        # 从 task config 构建自定义 criteria
        labels = None
        fallback_label = None
        if task_config is not None:
            labels = intent_router.build_criteria(
                label_set=list(getattr(task_config, "label_set", []) or []),
                descriptions=dict(getattr(task_config, "label_descriptions", {}) or {}),
            ) or None
            fallback_label = getattr(task_config, "fallback_label", None)

        logger.info(
            "router_decision_route model=%s path=gateway_decision labels=%s",
            decision_key,
            bool(labels),
            extra={"event": "router_decision_route", "model": decision_key, "custom_labels": bool(labels)},
        )

        started = time.perf_counter()
        step: dict[str, Any] = {
            "stage": "decision",
            "status": "running",
            "model": decision_key,
        }
        if trace is not None:
            trace.append(step)

        result = await self.gateway.decision(
            decision_key,
            state,
            labels=labels,
            timeout_s=120.0,
        )
        model_id = decision_key

        # 如果 decision 返回了 fallback 且 task 有指定 fallback_label，用它覆盖
        if fallback_label and result.get("fallback"):
            result["intent"] = fallback_label

        if trace is not None:
            step["status"] = "ok"
            step["intent"] = result.get("intent")
            step["confidence"] = result.get("confidence")
            step["fallback"] = bool(result.get("fallback"))
            step["path"] = result.pop("_path", "unknown")
            step["elapsed_ms"] = int((time.perf_counter() - started) * 1000)

        return result, model_id

    # ---- 模型锚点 getter（完全配置驱动，无硬编码 fallback）----

    def _decision_model(self, snapshot: dict[str, Any] | None = None) -> str:
        """三层第二阶段：决策模型；候选快照可覆盖 decision 锚点。"""
        from app.services.route_evaluation import model_anchor_override

        if snapshot is not None:
            found, value = model_anchor_override(snapshot, "decision")
            if found:
                return value
        runtime = self._get_settings()
        if hasattr(runtime, "model") and hasattr(runtime.model, "decision"):
            primary = runtime.model.decision.primary
            if primary:
                return primary
        return ""

    def _router_model(self, snapshot: dict[str, Any] | None = None) -> str:
        """三层第三阶段：兜底复核模型；候选快照可覆盖 reasoning 锚点。"""
        from app.services.route_evaluation import model_anchor_override

        if snapshot is not None:
            found, value = model_anchor_override(snapshot, "reasoning")
            if found:
                return value
        runtime = self._get_settings()
        if hasattr(runtime, "model") and hasattr(runtime.model, "reasoning"):
            primary = runtime.model.reasoning.primary
            if primary:
                return primary
        return ""

    @staticmethod
    def _candidate_settings(snapshot: dict[str, Any], runtime: Any) -> Any:
        from app.schemas.settings import RouterSettings
        from app.services.route_evaluation import router_config_overrides

        patch = router_config_overrides(snapshot)
        if not patch:
            return runtime.router
        values = runtime.router.model_dump(mode="json")
        values.update(patch)
        return RouterSettings.model_validate(values)

    async def _candidate_snapshot(self, rule: Any) -> dict[str, Any] | None:
        version = getattr(rule, "candidate_version", None)
        if version is None:
            return None
        try:
            from sqlalchemy import select

            from app.db.models import RouterConfigVersion
            from app.db.session import get_session_factory

            async with get_session_factory()() as session:
                row = (await session.execute(
                    select(RouterConfigVersion).where(RouterConfigVersion.version == int(version))
                )).scalar_one_or_none()
            if row is None:
                return None
            snapshot = json.loads(row.snapshot_json or "{}")
            return snapshot if isinstance(snapshot, dict) else None
        except Exception:  # noqa: BLE001 - 候选配置故障回退 stable
            logger.warning("router_candidate_snapshot_failed", exc_info=True)
            return None

    # ---- 以下方法签名不变，内部实现也不变（避免额外改动）----

    def _finalize(
        self,
        state: str,
        result: RouteResult,
        *,
        stage: str,
        task: str,
        tenant: str = "default",
        d1router_gap: float = 0.0,
        hit: bool = False,
        writeback: bool = False,
        writeback_reason: str = "",
        candidate_count: int = 0,
        top_sim: float = 0.0,
        gap: float = 0.0,
        sim_th: float = 0.0,
        gap_th: float = 0.0,
        vector_error: str = "",
        api_key_id: str | None = None,
        request_id: str | None = None,
        record_log: bool = True,
        tokens: int = 0,
    ) -> RouteResult:
        """落 route_log（异步、失败不影响响应）；向量层未提供日志能力时直接返回。"""
        if not record_log:
            return result
        record = getattr(self.vector_layer, "record_route", None) if self.vector_layer else None
        if record is None:
            return result
        entry = {
            "tenant": tenant,
            "task": task,
            "text_hash": hashlib.sha256(state.encode("utf-8")).hexdigest(),
            "text": state,
            "probabilities": result.probabilities,
            "trace": result.trace,
            "stage": stage,
            "intent": result.intent if isinstance(result.intent, str) else result.intent.value,
            "confidence": result.confidence,
            "top_sim": top_sim,
            "gap": gap,
            "sim_th": sim_th,
            "gap_th": gap_th,
            "d1router_gap": d1router_gap,
            "hit": hit,
            "writeback": writeback,
            "writeback_reason": writeback_reason,
            "candidate_count": candidate_count,
            "elapsed_ms": result.elapsed_ms,
            "source": result.source,
            "vector_error": vector_error,
            "decision_fallback": bool(result.fallback),
            "default_chat_fallback": bool(
                result.fallback
                and (
                    result.intent.value
                    if isinstance(result.intent, IntentLabel)
                    else str(result.intent)
                )
                == "chat"
            ),
            "api_key_id": api_key_id,
            "request_id": request_id,
            "tokens": max(int(tokens), 0),
        }
        try:
            task = asyncio.create_task(record(entry))
        except RuntimeError:  # 无运行事件循环时放弃日志，不影响结果
            return result
        self._log_tasks.add(task)
        task.add_done_callback(self._log_tasks.discard)
        return result

    def _schedule_writeback(
        self,
        state: str,
        base: dict[str, Any],
        generative: str | None,
        task: str,
        tenant: str,
    ) -> tuple[bool, str]:
        """静默信任回写：create_task 不阻塞主请求，返回 (是否调度, 未回写原因)。"""
        reason_fn = getattr(self.vector_layer, "writeback_reason", None) if self.vector_layer else None
        reason = reason_fn(state, base, generative, task, tenant) if reason_fn else "scheduled"
        if self.vector_layer is None or base.get("fallback"):
            return False, "disabled"
        if not get_config().get_bool("vector.writeback_enabled", True):
            return False, "disabled"
        if reason in {"disabled", "tombstoned", "exists", "gap_low"}:
            return False, reason
        handler = getattr(self.vector_layer, "maybe_writeback", None)
        if handler is None:
            legacy = getattr(self.vector_layer, "writeback", None)
            if legacy is None:
                return False, "disabled"
            handler = lambda s, b, g, t: legacy(s, str(b.get("intent", "")), b.get("probabilities") or {}, t, tenant)  # noqa: E731
        task_handle = asyncio.create_task(handler(state, base, generative, task, tenant))
        self._writeback_tasks.add(task_handle)
        task_handle.add_done_callback(self._writeback_tasks.discard)
        return True, reason or "scheduled"

    async def _rollout_mode(self, task: str, state: str) -> tuple[str, Any]:
        try:
            from app.db.session import get_session_factory
            from app.db.models import RouterRolloutRule
            from app.services.route_evaluation import select_rollout_mode
            from sqlalchemy import select

            async with get_session_factory()() as session:
                rule = (await session.execute(
                    select(RouterRolloutRule).where(RouterRolloutRule.task == task)
                )).scalar_one_or_none()
            return select_rollout_mode(rule, task, state), rule
        except Exception:  # noqa: BLE001 - 未迁移/DB 故障不得阻断稳定路由
            return "stable", None

    async def _run_shadow(
        self,
        state: str,
        task: str,
        tenant: str,
        rule: Any,
        snapshot: dict[str, Any] | None,
        stable_result: RouteResult,
    ) -> None:
        """隔离重放候选配置并记录差异；候选异常绝不影响 stable 响应。"""
        candidate_result: RouteResult | None = None
        if snapshot is not None:
            try:
                candidate_result = await self.route(
                    state,
                    task=task,
                    tenant=tenant,
                    include_trace=False,
                    allow_writeback=False,
                    _skip_rollout=True,
                    _config_snapshot=snapshot,
                    _record_log=False,
                )
            except Exception:  # noqa: BLE001 - 影子请求只记录失败，不影响线上
                logger.debug("router_shadow_candidate_failed", exc_info=True)
        await self._record_shadow(state, task, rule, stable_result, candidate_result)

    async def _record_shadow(
        self,
        state: str,
        task: str,
        rule: Any,
        result: RouteResult,
        candidate_result: RouteResult | dict[str, Any] | None = None,
    ) -> None:
        """记录稳定结果与隔离的候选重放结果，不改变本次真实响应。"""
        try:
            from app.db.models import RouterShadowLog
            from app.db.session import get_session_factory

            async with get_session_factory()() as session:
                session.add(RouterShadowLog(
                    id=__import__("uuid").uuid4().hex,
                    task=task,
                    request_hash=hashlib.sha256(state.encode("utf-8")).hexdigest(),
                    candidate_version=getattr(rule, "candidate_version", None),
                    stable_result_json=result.model_dump_json(),
                    candidate_result_json=(
                        candidate_result.model_dump_json()
                        if isinstance(candidate_result, RouteResult)
                        else json.dumps(candidate_result or {}, ensure_ascii=False)
                    ),
                ))
                await session.commit()
        except Exception:  # noqa: BLE001
            logger.debug("router_shadow_record_failed", exc_info=True)

    def _task_config(self, task: str) -> Any:
        store = getattr(self.vector_layer, "store", None) if self.vector_layer else None
        if store is None:
            return None
        try:
            return store.get_task(task)
        except Exception:  # noqa: BLE001 - 只用于日志字段
            return None

    def _task_tenant(self, task: str) -> str:
        config = self._task_config(task)
        return config.tenant if config is not None else "default"

    def _task_labels(self, task: str) -> set[str]:
        config = self._task_config(task)
        if config is None:
            return set()
        labels = getattr(config, "label_set", None) or []
        return {str(label) for label in labels}

    @staticmethod
    def _probability_gap(probabilities: dict[str, float]) -> float:
        values = sorted(probabilities.values(), reverse=True)
        if not values:
            return 0.0
        return values[0] - values[1] if len(values) > 1 else values[0]

    async def _vector_route(
        self,
        state: str,
        trace: list[dict[str, Any]] | None,
        task: str,
        tenant: str,
    ) -> tuple[VectorHit | None, dict[str, Any]]:
        """向量层前置旁路：命中即返回；未命中/异常返回 (None, stats) 继续决策模型。"""
        if self.vector_layer is None:
            return None, {}
        error: str | None = None
        try:
            hit = await self.vector_layer.route(state, task, tenant=tenant)
        except Exception as exc:  # noqa: BLE001 - 双保险，向量层异常不能影响线上可用性
            logger.warning(
                "vector_layer_failed",
                extra={"event": "vector_layer_failed", "error_type": type(exc).__name__},
            )
            hit = None
            error = type(exc).__name__

        stats_fn = getattr(self.vector_layer, "last_stats", None)
        stats: dict[str, Any] = dict(stats_fn() or {}) if stats_fn else {}
        if error:
            stats["error"] = error

        if hit is not None:
            # task 标签由 task 配置的 label_set 决定，不能用内置 IntentLabel 枚举截断。
            allowed_labels = self._task_labels(task)
            if allowed_labels and hit.label not in allowed_labels:
                logger.warning(
                    "vector_label_not_in_task",
                    extra={"event": "vector_label_not_in_task", "label": hit.label, "task": task},
                )
                hit = None

        if trace is not None:
            if hit is None:
                trace.append({"stage": "blacklist", "status": "miss"})
                trace.append(
                    {
                        "stage": "vector_layer",
                        "status": "error" if stats.get("error") else "miss",
                        "task": task,
                        "error": str(stats.get("error", "")),
                        "candidate_count": int(stats.get("candidate_count", 0)),
                        "top_sim": round(float(stats.get("top_sim", 0.0)), 4),
                        "gap": round(float(stats.get("gap", 0.0)), 4),
                        "sim_th": round(float(stats.get("sim_th", 0.0)), 4),
                        "gap_th": round(float(stats.get("gap_th", 0.0)), 4),
                        "miss_reason": str(stats.get("miss_reason", "")),
                        "embed_ms": int(stats.get("embed_ms", 0)),
                        "ann_ms": int(stats.get("ann_ms", 0)),
                        "total_ms": int(stats.get("total_ms", 0)),
                    }
                )
            elif hit.source == "blacklist":
                trace.append(
                    {
                        "stage": "blacklist",
                        "status": "hit",
                        "task": hit.task,
                        "label": hit.label,
                        "elapsed_ms": hit.total_ms,
                    }
                )
            else:
                trace.append({"stage": "blacklist", "status": "miss"})
                trace.append(
                    {
                        "stage": "vector_layer",
                        "status": "hit",
                        "task": hit.task,
                        "label": hit.label,
                        "sim": round(hit.sim, 4),
                        "vector_id": hit.vector_id,
                        "override": hit.override,
                        "candidate_count": hit.candidate_count,
                        "embed_ms": hit.embed_ms,
                        "ann_ms": hit.ann_ms,
                        "total_ms": hit.total_ms,
                    }
                )
        return hit, stats

    @staticmethod
    def _policy_step(
        settings: RouterSettings,
        base: dict[str, Any],
        low_confidence: bool,
        triggered: bool,
    ) -> dict[str, Any]:
        if not settings.fallback_enabled:
            reason = "disabled"
        elif low_confidence:
            reason = "low_confidence"
        elif base["fallback"]:
            reason = "decision_failed"
        else:
            reason = "confidence_ok"
        return {
            "stage": "policy",
            "status": "ok",
            "enabled": settings.fallback_enabled,
            "threshold": settings.fallback_threshold,
            "observed_confidence": base["confidence"],
            "decision_fallback": base["fallback"],
            "triggered": triggered,
            "reason": reason,
        }

    async def review_sample(self, state: str, hint: str) -> str | None:
        """后台质检：让兜底模型复核一条样本，base_hint 为样本当前标签。"""
        settings = self._get_settings().router
        if not settings.fallback_enabled:
            return None
        messages = [
            Message(
                role="system",
                content=(
                    "你是路由样本质检器。根据用户原文与样本标签，判断标签是否仍然正确。"
                    '只输出一个 JSON 对象：{"intent": "<类别>"}，不要解释。'
                ),
            ),
            Message(
                role="user",
                content=(
                    f"样本标签（base_hint）：{hint}\n"
                    f"用户输入：\n{state[:_STATE_CHAR_LIMIT]}"
                ),
            ),
        ]
        try:
            output = await self.gateway.complete(
                self._router_model(),
                messages,
                json=True,
                timeout_s=settings.fallback_timeout_s,
                options_override=_FALLBACK_OPTIONS,
            )
            parsed = self.gateway.verifier.verify_json(output.text, _GenerativeIntent)
            return parsed.intent.value
        except Exception as exc:  # noqa: BLE001 - 质检失败只记日志
            logger.warning(
                "router_recheck_failed",
                extra={"event": "router_recheck_failed", "error_type": type(exc).__name__},
            )
            return None

    async def _generative_route(
        self,
        state: str,
        base: dict[str, Any],
        settings: RouterSettings,
        trace: list[dict[str, Any]] | None,
        snapshot: dict[str, Any] | None = None,
    ) -> tuple[IntentLabel | None, int]:
        """返回复核结果与本轮实际 Token；未配置或失败时结果为 None。"""
        router_model_name = self._router_model(snapshot)
        if not router_model_name:
            # reasoning 锚点未配置 → 跳过兜底，不阻断主链路
            logger.info(
                "router_generative_skipped reason=reasoning_anchor_not_configured",
                extra={"event": "router_generative_skipped", "reason": "reasoning_anchor_not_configured"},
            )
            if trace is not None:
                trace.append({"stage": "generative_fallback", "status": "skipped", "reason": "reasoning_anchor_not_configured"})
            return None, 0

        sorted_probabilities = sorted(
            base["probabilities"].items(), key=lambda item: item[1], reverse=True
        )
        truncated = len(state) > _STATE_CHAR_LIMIT
        state_text = state[:_STATE_CHAR_LIMIT]
        if truncated:
            state_text += "\n…（输入过长，已截断）"
        probabilities_text = "\n".join(
            f"- {label}: {value:.4f}" for label, value in sorted_probabilities
        )
        messages = [
            Message(role="system", content=_GENERATIVE_SYSTEM_PROMPT),
            Message(
                role="user",
                content=(
                    f"用户输入：\n{state_text}\n\n"
                    f"轻量路由初判：{base['intent']}（confidence={base['confidence']:.4f}）\n"
                    f"候选概率（降序）：\n{probabilities_text}\n\n"
                    "请复核初判，仅在证据充分时改判。"
                ),
            ),
        ]
        started = time.perf_counter()
        step: dict[str, Any] = {
            "stage": "generative_fallback",
            "status": "running",
            "model": self._router_model(),
            "request": {
                "messages": [
                    {"role": message.role, "content": message.content} for message in messages
                ],
                "reused": {
                    "intent": base["intent"],
                    "confidence": base["confidence"],
                    "probabilities": dict(sorted_probabilities),
                },
                "state_truncated": truncated,
                "options": dict(_FALLBACK_OPTIONS),
                "timeout_s": settings.fallback_timeout_s,
            },
            "attempts": [],
        }
        if trace is not None:
            trace.append(step)

        base_messages = messages
        last_error = ""
        total_tokens = 0
        for attempt in (1, 2):
            attempt_started = time.perf_counter()
            entry: dict[str, Any] = {"attempt": attempt}
            step["attempts"].append(entry)
            try:
                output = await self.gateway.complete(
                    self._router_model(),
                    base_messages,
                    json=True,
                    timeout_s=settings.fallback_timeout_s,
                    options_override=_FALLBACK_OPTIONS,
                )
                entry["response"] = output.text
                total_tokens += int(output.prompt_tokens or 0) + int(output.completion_tokens or 0)
                if output.thinking:
                    entry["thinking"] = output.thinking
                try:
                    parsed = self.gateway.verifier.verify_json(output.text, _GenerativeIntent)
                except Exception as parse_exc:  # noqa: BLE001 - 记录后重试
                    last_error = f"{type(parse_exc).__name__}: {parse_exc}"
                    entry["error"] = last_error
                    if attempt == 1:
                        entry["elapsed_ms"] = int((time.perf_counter() - attempt_started) * 1000)
                        base_messages = [
                            *base_messages,
                            Message(role="assistant", content=output.text),
                            Message(
                                role="user",
                                content="输出必须是合法 JSON，且 intent 必须是允许的类别之一。",
                            ),
                        ]
                        continue
                    break

                entry["parsed"] = {"intent": parsed.intent.value}
                entry["elapsed_ms"] = int((time.perf_counter() - attempt_started) * 1000)
                step["status"] = "ok"
                step["parsed"] = {"intent": parsed.intent.value}
                step["elapsed_ms"] = int((time.perf_counter() - started) * 1000)
                return parsed.intent, total_tokens
            except Exception as exc:  # noqa: BLE001 - 兜底失败时保留决策层结果
                last_error = f"{type(exc).__name__}: {exc}"
                entry["error"] = last_error
                entry["elapsed_ms"] = int((time.perf_counter() - attempt_started) * 1000)
                break

        step["status"] = "error"
        step["error"] = last_error or "invalid_output"
        step["elapsed_ms"] = int((time.perf_counter() - started) * 1000)
        logger.warning(
            "router_generative_failed %s",
            last_error or "invalid_output",
            extra={
                "event": "router_generative_failed",
                "error_type": "router_generative_failed",
                "model": self._router_model(),
            },
        )
        return None, total_tokens
