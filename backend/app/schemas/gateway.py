"""网关 API schemas（P7 + P8 队列控制扩展）。"""

from __future__ import annotations

from pydantic import BaseModel, Field


class LaneCallItem(BaseModel):
    """单条在途/等待调用的明细（供队列列表展示）。"""

    req_id: str
    priority: int
    acquired_at: float | None = None  # 在途才有（monotonic）
    enqueued_at: float | None = None  # 等待才有（monotonic）
    source: str | None = None
    agent_id: str | None = None
    task_id: str | None = None
    run_id: str | None = None


class LaneState(BaseModel):
    key: str
    max_concurrency: int
    in_flight: int
    waiting: int
    paused: bool
    paused_reason: str = ""
    breaker_state: str
    breaker_failure_count: int
    breaker_total_count: int
    estimated_wait_s: float = 0.0
    interactive_pending: bool = False
    # P8 扩展：明细
    in_flight_items: list[LaneCallItem] = Field(default_factory=list)
    waiting_items: list[LaneCallItem] = Field(default_factory=list)


class LaneSnapshotResponse(BaseModel):
    lanes: list[LaneState]


class LanePauseRequest(BaseModel):
    reason: str = "maintenance"


class CallActionResponse(BaseModel):
    """取消/插队操作的统一返回。"""

    success: bool
    req_id: str
    lane_key: str
    message: str = ""


class ModelCallLogResponse(BaseModel):
    id: str
    call_id: str
    ts_queued: str
    ts_started: str | None
    ts_finished: str | None
    source: str
    priority: int
    request_id: str | None
    message_id: str | None
    task_id: str | None
    run_id: str | None
    agent_id: str | None
    api_key_id: str | None = None
    subject: str | None = None
    estimated: bool = False
    cost_amount: float = 0.0
    target: str
    registry_key: str | None
    provider_key: str
    model_id: str | None
    op: str
    status: str
    attempt: int
    error_type: str | None
    http_status: int | None
    queue_wait_ms: int
    ttft_ms: int | None
    duration_ms: int | None
    prompt_tokens: int
    completion_tokens: int
    tokens_per_sec: float | None
    batch_size: int | None
    prompt_preview: str
    output_preview: str
    options_json: str
    detail_ref: str | None


class ModelCallListResponse(BaseModel):
    items: list[ModelCallLogResponse]
    total: int


class ModelCallStatsResponse(BaseModel):
    total: int
    success: int
    error: int
    total_prompt_tokens: int
    total_completion_tokens: int
    avg_duration_ms: float
    avg_queue_wait_ms: float
    by_provider: dict[str, int] = Field(default_factory=dict)
    by_op: dict[str, int] = Field(default_factory=dict)
