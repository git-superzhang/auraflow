"""模型调用摘要与详情构造。

从 ModelGateway._record_finish 提取的纯数据构造；实际持久化仍由
CallRecorder 完成。fallback 候选共享逻辑 call_id，但 attempt>1 的
数据库日志 ID 必须唯一。
"""

from __future__ import annotations

import hashlib
from typing import Any

from app.db.base import utcnow_iso
from app.infra.gateway.context import CallRecord

_PREVIEW_CHARS = 2000


def truncate_preview(value: str, limit: int = _PREVIEW_CHARS) -> str:
    text = str(value or "")
    return text if len(text) <= limit else text[:limit] + "…"


def build_call_record(
    *,
    call_id: str,
    ctx: Any,
    target: str,
    model: Any,
    op: str,
    status: str,
    error: Exception | None,
    prompt_tokens: int | None,
    completion_tokens: int | None,
    tokens_per_sec: float | None,
    queue_waited_ms: int,
    ts_queued: str,
    ts_started: str | None,
    attempt: int = 1,
    duration_ms: int | None = None,
    ttft_ms: int | None = None,
    batch_size: int | None = None,
    prompt_preview: str = "",
    output_preview: str = "",
    options_json: str = "",
    usage_estimated: bool | None = None,
) -> tuple[CallRecord, dict[str, Any], str]:
    if attempt > 1:
        call_id = hashlib.sha256(
            f"{call_id}:attempt:{attempt}".encode("utf-8")
        ).hexdigest()[:32]
    finish_ts = utcnow_iso()
    estimated = bool(prompt_tokens is None or completion_tokens is None)
    if usage_estimated is not None:
        estimated = estimated or bool(usage_estimated)
    record = CallRecord(
        call_id=call_id,
        ts_queued=ts_queued,
        ts_started=ts_started,
        ts_finished=finish_ts,
        source=ctx.source,
        priority=int(ctx.priority),
        request_id=ctx.request_id,
        message_id=ctx.message_id,
        task_id=ctx.task_id,
        run_id=ctx.run_id,
        agent_id=ctx.agent_id,
        api_key_id=ctx.api_key_id,
        subject=ctx.subject,
        estimated=estimated,
        cost_amount=(
            float(prompt_tokens or 0) * model.input_cost_per_million / 1_000_000
            + float(completion_tokens or 0) * model.output_cost_per_million / 1_000_000
        ),
        target=target,
        registry_key=model.key,
        provider_key=model.provider_key,
        model_id=model.model_id,
        op=op,
        status=status,
        attempt=attempt,
        error_type=type(error).__name__ if error else None,
        http_status=None,
        queue_wait_ms=queue_waited_ms,
        ttft_ms=ttft_ms,
        duration_ms=duration_ms,
        prompt_tokens=prompt_tokens or 0,
        completion_tokens=completion_tokens or 0,
        tokens_per_sec=tokens_per_sec,
        batch_size=batch_size,
        prompt_preview=truncate_preview(prompt_preview),
        output_preview=truncate_preview(output_preview),
        options_json=options_json or "{}",
    )
    detail = {
        "messages": [],
        "output_text": output_preview,
        "error": str(error) if error else None,
        "model_key": model.key,
        "provider_key": model.provider_key,
        "model_id": model.model_id,
        "status": status,
        "attempt": attempt,
        "ts_queued": ts_queued,
        "ts_started": ts_started,
        "ts_finished": finish_ts,
    }
    return record, detail, call_id
