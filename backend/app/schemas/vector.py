"""向量层配置页 API 的 Pydantic schema。
依赖：pydantic；不依赖数据库与索引实现。
关系：仅被 api/routes/vector_admin.py 使用，与内部 JSON 结构解耦。
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class TaskInfo(BaseModel):
    task: str
    tenant: str
    label_set: list[str]
    label_descriptions: dict[str, str] = Field(default_factory=dict)
    sim_th: float
    gap_th: float
    sample_count: int
    max_samples: int
    enabled: bool
    last_recalc_at: str | None = None
    last_recalc_reason: str | None = None
    conf_high: float = 0.0
    recheck_rate: float = 0.0
    quarantined: int = 0
    observing: int = 0
    sample_share: float = 0.0
    last_hit_at: str | None = None
    params: dict[str, str] = Field(default_factory=dict)


class TaskUpsertRequest(BaseModel):
    task: str = Field(min_length=1)
    tenant: str = "default"
    label_set: list[str] = Field(default_factory=list)
    label_descriptions: dict[str, str] = Field(default_factory=dict)
    max_samples: int | None = None


class TaskToggleRequest(BaseModel):
    enabled: bool


class BlacklistEntry(BaseModel):
    tenant: str = "default"
    task: str
    normalized: str
    label: str


class SampleItem(BaseModel):
    id: str
    task: str
    text: str = ""
    label: str
    status: str
    protected: bool = False
    source: str = "auto"
    hit_count: int = 0
    last_hit_at: str | None = None
    created_at: str | None = None
    active_days: int = 0
    consistency: float = 1.0
    confirmations: int = 0
    quarantine_reason: str | None = None
    weight: float = 1.0
    supersedes: list[str] = Field(default_factory=list)
    suggested_label: str | None = None
    quarantined_at: str | None = None


class SamplePage(BaseModel):
    items: list[SampleItem]
    total: int
    limit: int
    offset: int


class SampleReportRequest(BaseModel):
    reason: str = Field(default="manual_report", max_length=200)


class OverrideCreateRequest(BaseModel):
    task: str
    tenant: str = "default"
    text: str = Field(min_length=1)
    label: str = Field(min_length=1)


class RouteLogItem(BaseModel):
    id: str
    ts: str
    tenant: str
    task: str
    text_hash: str
    text: str = ""
    stage: str
    intent: str
    confidence: float
    top_sim: float
    gap: float
    sim_th: float
    gap_th: float
    d1router_gap: float
    hit: bool
    writeback: bool
    writeback_reason: str = ""
    candidate_count: int = 0
    elapsed_ms: int
    source: str
    probabilities: dict[str, float] = Field(default_factory=dict)
    trace: list[dict] = Field(default_factory=list)
    feedback: Literal["correct", "misrouted"] | None = None
    correct_label: str | None = None
    feedback_at: str | None = None
    vector_error: str = ""
    decision_fallback: bool = False
    default_chat_fallback: bool = False
    api_key_id: str | None = None
    request_id: str | None = None
    tokens: int = 0


class VectorTestRequest(BaseModel):
    """在线测试：显式指定测试租户与 task，样本与线上隔离。"""

    tenant: str = "default"
    task: str
    state: str = Field(min_length=1)


class ParamItem(BaseModel):
    key: str
    value: str | int | float | bool
    default: str
    source: str
    group: str
    label: str
    kind: str
    description: str
    minimum: float | None = None
    maximum: float | None = None
    step: float = 0.01
    readonly: bool = False
    deprecated: bool = False
    advisory: bool = False


class ParamsUpdateRequest(BaseModel):
    values: dict[str, str | int | float | bool]
    task: str | None = None


class ParamsClearRequest(BaseModel):
    keys: list[str]
    task: str | None = None


class BatchTombstoneRequest(BaseModel):
    task: str
    pattern: str = Field(min_length=1, max_length=500)


class RestoreSampleRequest(BaseModel):
    label: str | None = None


class RouteLogPage(BaseModel):
    items: list[RouteLogItem]
    total: int
    limit: int
    offset: int


class TaskHealth(BaseModel):
    task: str
    sample_count: int
    protected: int
    active: int
    quarantined: int
    sim_th: float
    gap_th: float
    last_recalc_at: str | None = None


class HealthResponse(BaseModel):
    tasks: list[TaskHealth]
    total_samples: int
    sample_requests: int
    hit_rate: float
    avg_elapsed_ms: float


class ReindexResponse(BaseModel):
    indexed: int
    backend: str


class RouteFeedbackRequest(BaseModel):
    """人工纠错标记：misrouted 需给出正确标签；none 表示撤销。"""

    feedback: Literal["correct", "misrouted", "none"] = "misrouted"
    correct_label: str | None = None
    apply_override: bool = False


class MetricOverview(BaseModel):
    total: int
    hit_rate: float
    misroute_rate: float
    p50_ms: int
    p95_ms: int
    errors: int
    writeback: int


class MetricBucket(BaseModel):
    ts: str
    total: int
    hit: int
    by_stage: dict[str, int] = Field(default_factory=dict)
    p50_ms: int
    p95_ms: int
    errors: int
    misrouted: int


class MetricsResponse(BaseModel):
    range: str
    bucket: str
    since: str
    overview: MetricOverview
    previous: MetricOverview
    buckets: list[MetricBucket]
