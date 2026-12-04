"""Key 级准入与用量核算（单机、SQLite、少量调用方）。"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from app.api.errors import ApiError
from app.db.models import ApiKey, ApiUsage, ModelCallLog
from app.db.session import get_session_factory
from app.services.api_keys import ApiKeyPrincipal


@dataclass(eq=False)
class Lease:
    key_id: str
    released: bool = False

    async def release(self) -> None:
        if self.released:
            return
        self.released = True
        _active.get(self.key_id, {}).discard(self)


_active: dict[str, set[Lease]] = {}
_lock = asyncio.Lock()


async def _window_tokens(key_id: str, seconds: int = 60) -> int:
    from app.db.base import utc_after

    since = utc_after(-seconds)
    async with get_session_factory()() as session:
        total = await session.execute(
            select(func.coalesce(func.sum(ApiUsage.tokens), 0)).where(
                ApiUsage.api_key_id == key_id,
                ApiUsage.ts >= since,
            )
        )
        return int(total.scalar_one() or 0)


def _period_start(period: str, previous: str | None) -> str:
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    if period == "total":
        return previous or now.isoformat()
    if period == "day":
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    else:
        start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return start.isoformat()


async def _reset_if_new_period(key_id: str, row: ApiKey) -> None:
    start = _period_start(row.budget_period, row.budget_period_start)
    if row.budget_period == "total" or row.budget_period_start == start:
        return
    async with get_session_factory()() as session:
        await session.execute(
            update(ApiKey)
            .where(ApiKey.id == key_id, ApiKey.budget_period_start != start)
            .values(spent_tokens=0, spent_amount=0.0, budget_period_start=start)
        )
        await session.commit()
    row.spent_tokens = 0
    row.spent_amount = 0.0


def _budget_exhausted(row: ApiKey) -> bool:
    return (row.token_budget > 0 and row.spent_tokens >= row.token_budget) or (
        row.budget_amount > 0 and row.spent_amount >= row.budget_amount
    )


async def authorize_candidate(ctx: Any, model: Any) -> None:
    """fallback 到每个实际候选前再次检查预算和云端限制。"""
    key_id = getattr(ctx, "api_key_id", None) or getattr(ctx, "id", None)
    if not key_id:
        return
    async with get_session_factory()() as session:
        row = await session.get(ApiKey, key_id)
    if row is None:
        raise ApiError("api_key_invalid", status_code=401)
    allowed_models = set(json.loads(row.allowed_models_json or "[]"))
    if allowed_models and model.key not in allowed_models and "admin" not in set(
        json.loads(row.scopes_json or "[]")
    ):
        raise ApiError(
            "api_key_model_forbidden",
            status_code=403,
            message=f"模型不在 Key 白名单内: {model.key}",
            details={"registry_key": model.key},
        )
    await _reset_if_new_period(key_id, row)
    if not _budget_exhausted(row):
        return
    if row.budget_policy == "allow_overage":
        import logging

        logging.getLogger(__name__).warning(
            "api_key_budget_overage_allowed",
            extra={"event": "api_key_budget_overage_allowed", "api_key_id": key_id},
        )
        return
    provider_type = str(getattr(model, "provider_type", ""))
    if row.budget_policy == "local_only" and provider_type in {"ollama", "llamacpp"}:
        return
    raise ApiError(
        "api_key_budget_exceeded",
        message="预算已耗尽，且当前候选不在允许的本地范围内",
        details={"registry_key": getattr(model, "key", None), "provider_type": provider_type},
    )


async def acquire(principal: ApiKeyPrincipal, estimated_tokens: int = 0) -> Lease:
    """在 Provider Lane 前检查 RPM/TPM/并发/预算。

    0 表示不限制。RPM 通过最近 60 秒 ApiUsage 请求数计算；TPM 同时考虑
    已入账 token 和本次请求的估算 max_tokens，避免流式结束才发现超支。
    """
    if principal.rpm_limit > 0 or principal.tpm_limit > 0:
        from app.db.base import utc_after

        since = utc_after(-60)
        async with get_session_factory()() as session:
            if principal.rpm_limit > 0:
                count = await session.execute(
                    select(func.count()).select_from(ApiUsage).where(
                        ApiUsage.api_key_id == principal.id,
                        ApiUsage.ts >= since,
                        ApiUsage.status_code > 0,
                    )
                )
                if int(count.scalar_one() or 0) >= principal.rpm_limit:
                    raise ApiError("api_key_quota_exceeded", message="RPM 已达上限")
            if principal.tpm_limit > 0:
                tokens = await session.execute(
                    select(func.coalesce(func.sum(ApiUsage.tokens), 0)).where(
                        ApiUsage.api_key_id == principal.id,
                        ApiUsage.ts >= since,
                    )
                )
                if int(tokens.scalar_one() or 0) + max(estimated_tokens, 0) > principal.tpm_limit:
                    raise ApiError("api_key_quota_exceeded", message="TPM 已达上限")

    if principal.token_budget > 0 or principal.budget_amount > 0:
        async with get_session_factory()() as session:
            row = await session.get(ApiKey, principal.id)
            if row is None:
                raise ApiError("api_key_invalid", status_code=401)
            await _reset_if_new_period(principal.id, row)
            if _budget_exhausted(row) and row.budget_policy == "reject":
                raise ApiError(
                    "api_key_budget_exceeded",
                    message="Key 预算已耗尽；请调整预算或使用允许的本地策略",
                    details={"budget_policy": row.budget_policy},
                )

    lease = Lease(principal.id)
    if principal.concurrent_limit > 0:
        async with _lock:
            current = _active.setdefault(principal.id, set())
            if len(current) >= principal.concurrent_limit:
                raise ApiError("api_key_quota_exceeded", message="并发请求已达上限")
            current.add(lease)
    else:
        _active.setdefault(principal.id, set()).add(lease)
    return lease


async def record_model_call_usage(record: Any) -> None:
    """把后台模型调用按 call_id 幂等计入 Key 用量与预算。

    公共同步请求仍在请求结束按 request_id 汇总，因此这里只处理后台 Agent；
    同一 call_id 的重复回调、Worker 重试或记录重试不会重复增加 spent_*。
    取消记录即使未写 model_call_log，也可凭同一 CallRecord 入账。
    """
    key_id = getattr(record, "api_key_id", None)
    if not key_id or getattr(record, "source", None) == "public":
        return
    tokens = int(getattr(record, "prompt_tokens", 0) or 0) + int(
        getattr(record, "completion_tokens", 0) or 0
    )
    amount = float(getattr(record, "cost_amount", 0.0) or 0.0)
    call_id = str(getattr(record, "call_id", "") or "")
    if not call_id:
        return
    async with get_session_factory()() as session:
        try:
            session.add(ApiUsage(
                id=call_id,
                api_key_id=key_id,
                request_id=getattr(record, "request_id", None),
                operation="agent.model_call",
                status_code=200 if record.status == "ok" else 502,
                tokens=tokens,
                amount=amount,
                estimated=bool(getattr(record, "estimated", False)),
                run_id=getattr(record, "run_id", None),
                task_id=getattr(record, "task_id", None),
                registry_key=getattr(record, "registry_key", None),
                error_code=getattr(record, "error_type", None),
                elapsed_ms=int(getattr(record, "duration_ms", 0) or 0),
            ))
            await session.flush()
            result = await session.execute(
                update(ApiKey)
                .where(ApiKey.id == key_id)
                .values(
                    spent_tokens=ApiKey.spent_tokens + tokens,
                    spent_amount=ApiKey.spent_amount + amount,
                )
            )
            if result.rowcount != 1:
                raise ApiError("api_key_invalid", status_code=401)
            await session.commit()
        except IntegrityError:
            # 同一模型调用已入账：回滚本次插入及预算增量。
            await session.rollback()
        except Exception:
            await session.rollback()
            raise


async def record_request(
    principal: ApiKeyPrincipal,
    *,
    operation: str,
    status_code: int,
    elapsed_ms: int,
    request_id: str | None = None,
    error_code: str | None = None,
    run_id: str | None = None,
    task_id: str | None = None,
    tokens: int = 0,
    amount: float = 0.0,
    estimated: bool = False,
    registry_key: str | None = None,
) -> None:
    from app.db import repo

    await repo.insert_api_usage({
        "api_key_id": principal.id,
        "request_id": request_id,
        "operation": operation,
        "status_code": status_code,
        "tokens": max(tokens, 0),
        "amount": amount,
        "estimated": estimated,
        "run_id": run_id,
        "task_id": task_id,
        "registry_key": registry_key,
        "error_code": error_code,
        "elapsed_ms": max(elapsed_ms, 0),
    })
    if tokens or amount:
        async with get_session_factory()() as session:
            await session.execute(
                update(ApiKey)
                .where(ApiKey.id == principal.id)
                .values(
                    spent_tokens=ApiKey.spent_tokens + max(tokens, 0),
                    spent_amount=ApiKey.spent_amount + amount,
                )
            )
            await session.commit()


async def sync_call_usage(principal: ApiKeyPrincipal, request_id: str) -> tuple[int, float, bool]:
    """汇总某个 request 的实际模型调用，避免 fallback 成本记到别名。"""
    async with get_session_factory()() as session:
        result = await session.execute(
            select(
                func.coalesce(func.sum(ModelCallLog.prompt_tokens + ModelCallLog.completion_tokens), 0),
                func.coalesce(func.sum(ModelCallLog.cost_amount), 0),
                func.max(ModelCallLog.estimated),
            ).where(
                ModelCallLog.api_key_id == principal.id,
                ModelCallLog.request_id == request_id,
                ModelCallLog.status == "ok",
            )
        )
        tokens, amount, estimated = result.one()
    return int(tokens or 0), float(amount or 0.0), bool(estimated)
