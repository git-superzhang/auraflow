"""SQLAlchemy 表模型，对应 docs/02-架构/存储设计.md。

共 12 张表：11 张 ORM 映射表 + 1 张 FTS5 虚拟表 chunks_fts。
FTS5 虚拟表无法用 ORM 映射，以 DDL 常量形式提供，由 Alembic 迁移创建。
"""

from __future__ import annotations

from sqlalchemy import Boolean, Float, ForeignKey, Index, Integer, BigInteger, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, utcnow_iso


class User(Base):
    """用户（第一阶段仅单管理员）。"""

    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    username: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False, default=utcnow_iso)


class ChatSession(Base):
    """对话会话。"""

    __tablename__ = "chat_sessions"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False, default="新对话")
    message_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False, default=utcnow_iso)
    updated_at: Mapped[str] = mapped_column(String(32), nullable=False, default=utcnow_iso)


class ChatMessage(Base):
    """会话消息（流式累积后落库）。"""

    __tablename__ = "chat_messages"
    __table_args__ = (
        Index("idx_messages_session", "session_id"),
        Index("idx_messages_status", "status"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(32), ForeignKey("chat_sessions.id"), nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    search_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="none")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="streaming")
    citations: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    model: Mapped[str | None] = mapped_column(String(64), nullable=True)
    prompt_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    request_id: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False, default=utcnow_iso)


class Task(Base):
    """业务请求。"""

    __tablename__ = "tasks"
    __table_args__ = (
        Index("idx_tasks_status", "status"),
        Index("idx_tasks_agent", "agent_id"),
        Index("idx_tasks_tier", "tier"),
        Index("idx_tasks_lease", "status", "lease_expires_at"),
        Index("idx_tasks_available", "status", "available_at"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    type: Mapped[str] = mapped_column(String(64), nullable=False)
    tier: Mapped[str] = mapped_column(String(16), nullable=False, default="background")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="queued")
    agent_id: Mapped[str] = mapped_column(String(64), nullable=False)
    input: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    scheduled_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    timeout_s: Mapped[int] = mapped_column(Integer, nullable=False, default=600)
    # P8 §8：编排任务关联（单 Agent 任务为 NULL）
    workflow_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    step_seq: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # P1：编排步骤级模型覆盖，Worker 建 Run 时透传
    model_overrides_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    # P7/P1：任务来源、配置实例、调度计划与批处理进度
    source: Mapped[str | None] = mapped_column(String(16), nullable=True, default="")
    schedule_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    agent_config_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    progress_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    partial: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # P2：DB 队列租约与重试
    available_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    lease_owner: Mapped[str | None] = mapped_column(String(128), nullable=True)
    lease_expires_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    heartbeat_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=4)
    last_error: Mapped[str | None] = mapped_column(String(64), nullable=True)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    idempotency_scope: Mapped[str] = mapped_column(String(64), nullable=False, default="default")
    request_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    api_key_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    prompt_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    prompt_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False, default=utcnow_iso)
    started_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    finished_at: Mapped[str | None] = mapped_column(String(32), nullable=True)


class Run(Base):
    """Task 的一次执行。"""

    __tablename__ = "runs"
    __table_args__ = (
        Index("idx_runs_task", "task_id"),
        Index("idx_runs_status", "status"),
        Index("idx_runs_task_seq", "task_id", "seq", unique=True),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    task_id: Mapped[str] = mapped_column(String(32), ForeignKey("tasks.id"), nullable=False)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="created")
    agent_id: Mapped[str] = mapped_column(String(64), nullable=False)
    agent_version: Mapped[str] = mapped_column(String(32), nullable=False)
    model_profile: Mapped[str | None] = mapped_column(String(64), nullable=True)
    input: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    error_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    timeout_s: Mapped[int] = mapped_column(Integer, nullable=False, default=600)
    # P1：模型覆盖（由任务透传，P7 迁移已加列）
    model_overrides_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    # P8 §7.2：成功后持久化 Agent 输出，供编排数据映射取数
    output_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    finished_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # P2：Run 级租约/心跳与取消
    lease_owner: Mapped[str | None] = mapped_column(String(128), nullable=True)
    lease_expires_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    heartbeat_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class Step(Base):
    """Run 内的步骤。"""

    __tablename__ = "steps"
    __table_args__ = (Index("idx_steps_run", "run_id"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(32), ForeignKey("runs.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    order: Mapped[int] = mapped_column("order", Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    input: Mapped[str | None] = mapped_column(Text, nullable=True)
    output: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    finished_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class Checkpoint(Base):
    """断点数据，供恢复使用。"""

    __tablename__ = "checkpoints"
    __table_args__ = (Index("idx_checkpoints_run", "run_id"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(32), ForeignKey("runs.id"), nullable=False)
    step_name: Mapped[str] = mapped_column(String(64), nullable=False)
    data: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    created_at: Mapped[str] = mapped_column(String(32), nullable=False, default=utcnow_iso)


class Artifact(Base):
    """执行产物。"""

    __tablename__ = "artifacts"
    __table_args__ = (
        Index("idx_artifacts_run", "run_id"),
        Index("idx_artifacts_hash", "content_hash"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(32), ForeignKey("runs.id"), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    storage_path: Mapped[str] = mapped_column(Text, nullable=False)
    meta: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    created_at: Mapped[str] = mapped_column(String(32), nullable=False, default=utcnow_iso)


class Document(Base):
    """知识库文档。"""

    __tablename__ = "documents"
    __table_args__ = (Index("idx_documents_status", "status"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="uploaded")
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    tags: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    chunk_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False, default=utcnow_iso)
    updated_at: Mapped[str] = mapped_column(String(32), nullable=False, default=utcnow_iso)


class Chunk(Base):
    """文档分块（含向量 JSON 与源文偏移）。"""

    __tablename__ = "chunks"
    __table_args__ = (
        Index("idx_chunks_document", "document_id"),
        Index("idx_chunks_model", "embedding_model"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    document_id: Mapped[str] = mapped_column(String(32), ForeignKey("documents.id"), nullable=False)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    embedding: Mapped[str | None] = mapped_column(Text, nullable=True)
    embedding_model: Mapped[str | None] = mapped_column(String(64), nullable=True)
    token_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    position_start: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    position_end: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False, default=utcnow_iso)


class EventRecord(Base):
    """SSE 事件记录（断线回放锚点）。"""

    __tablename__ = "event_records"
    __table_args__ = (
        Index("idx_events_scope", "scope", "scope_id"),
        Index("idx_events_scope_seq", "scope", "scope_id", "seq", unique=True),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    scope: Mapped[str] = mapped_column(String(16), nullable=False)
    scope_id: Mapped[str] = mapped_column(String(32), nullable=False)
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    payload: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    created_at: Mapped[str] = mapped_column(String(32), nullable=False, default=utcnow_iso)


class AppSetting(Base):
    """运行时配置（通用对话的模型 / 搜索参数覆盖，JSON 存 TEXT）。

    单行 key/value：key 固定为 "runtime"，value 为 JSON 序列化后的配置快照。
    """

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    updated_at: Mapped[str] = mapped_column(String(32), nullable=False, default=utcnow_iso)


class RouteLog(Base):
    """向量层路由决策日志（docs/03-模块/向量层.md §3.6）。"""

    __tablename__ = "route_log"
    __table_args__ = (
        Index("idx_route_log_task_ts", "task", "ts"),
        Index("idx_route_log_stage", "stage"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    ts: Mapped[str] = mapped_column(String(32), nullable=False, default=utcnow_iso)
    tenant: Mapped[str] = mapped_column(String(64), nullable=False, default="default")
    task: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    text_hash: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    stage: Mapped[str] = mapped_column(String(16), nullable=False, default="")
    intent: Mapped[str] = mapped_column(String(16), nullable=False, default="")
    confidence: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    top_sim: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    gap: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    sim_th: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    gap_th: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    d1router_gap: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    hit: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    writeback: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    writeback_reason: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    candidate_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    elapsed_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="")
    probabilities: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    trace: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    # 人工纠错反馈：correct / misrouted / NULL（未标记）
    feedback: Mapped[str | None] = mapped_column(String(16), nullable=True)
    correct_label: Mapped[str | None] = mapped_column(String(16), nullable=True)
    feedback_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # 向量层异常哨兵：异常类型名，正常为空串（docs/06-运维/监控告警.md）
    vector_error: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    api_key_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 决策失败的安全默认 chat 与生成式复核 fallback 分开统计。
    decision_fallback: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    default_chat_fallback: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


# ---- 模型注册中心（P6） ----


class ModelProvider(Base):
    """模型提供商（在哪跑）：Ollama / llama.cpp / 云端 OpenAI 兼容。"""

    __tablename__ = "model_providers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    key: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    type: Mapped[str] = mapped_column(String(32), nullable=False)
    base_url: Mapped[str] = mapped_column(Text, nullable=False)
    api_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    timeout_s: Mapped[float] = mapped_column(Float, nullable=False, default=60.0)
    extra_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    health: Mapped[str] = mapped_column(String(16), nullable=False, default="unknown")
    last_check_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False, default=utcnow_iso)
    updated_at: Mapped[str] = mapped_column(String(32), nullable=False, default=utcnow_iso)


class ModelRegistry(Base):
    """注册模型（跑什么、干什么）：业务引用的唯一真相源。"""

    __tablename__ = "model_registry"
    __table_args__ = (
        UniqueConstraint("provider_id", "model_id", name="uq_registry_provider_model"),
        Index("idx_registry_role", "role"),
        Index("idx_registry_provider", "provider_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    key: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    provider_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("model_providers.id"), nullable=False
    )
    model_id: Mapped[str] = mapped_column(String(128), nullable=False)
    display_name: Mapped[str] = mapped_column(String(128), nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    tags_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    context: Mapped[int | None] = mapped_column(Integer, nullable=True)
    params_b: Mapped[float | None] = mapped_column(Float, nullable=True)
    quant: Mapped[str | None] = mapped_column(String(32), nullable=True)
    dim: Mapped[int | None] = mapped_column(Integer, nullable=True)
    capabilities: Mapped[str] = mapped_column(Text, nullable=False, default="chat,stream")
    temperature: Mapped[float | None] = mapped_column(Float, nullable=True)
    max_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    keep_alive: Mapped[str | None] = mapped_column(String(32), nullable=True)
    slot_type: Mapped[str] = mapped_column(String(16), nullable=False, default="resident")
    provider_extra_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    input_cost_per_million: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    output_cost_per_million: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False, default=utcnow_iso)
    updated_at: Mapped[str] = mapped_column(String(32), nullable=False, default=utcnow_iso)


# ---- P3：开放接口 API Key 与调用归因 ----


class ApiKey(Base):
    """可信内网调用方密钥；只保存 HMAC 摘要，不保存明文。"""

    __tablename__ = "api_keys"
    __table_args__ = (
        Index("idx_api_keys_prefix", "key_prefix"),
        Index("idx_api_keys_enabled", "enabled"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    key_prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    key_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    subject: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, default="default")
    scopes_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    allowed_models_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    allowed_agents_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    allowed_workflows_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    allowed_tasks_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    allowed_tenants_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    expires_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    last_used_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    rpm_limit: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tpm_limit: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    concurrent_limit: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    token_budget: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    budget_amount: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    budget_period: Mapped[str] = mapped_column(String(16), nullable=False, default="month")
    budget_policy: Mapped[str] = mapped_column(String(24), nullable=False, default="reject")
    spent_tokens: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    spent_amount: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    budget_period_start: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False, default=utcnow_iso)
    updated_at: Mapped[str] = mapped_column(String(32), nullable=False, default=utcnow_iso)
    revoked_at: Mapped[str | None] = mapped_column(String(32), nullable=True)


class ApiUsage(Base):
    """按请求持久化的 Key 用量；token/成本以实际模型调用记录汇总。"""

    __tablename__ = "api_usage"
    __table_args__ = (
        Index("idx_api_usage_key_ts", "api_key_id", "ts"),
        Index("idx_api_usage_request", "request_id"),
        Index("idx_api_usage_run", "run_id"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    api_key_id: Mapped[str] = mapped_column(String(32), nullable=False)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    operation: Mapped[str] = mapped_column(String(32), nullable=False)
    status_code: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    amount: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    estimated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    run_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    task_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    registry_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    elapsed_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    ts: Mapped[str] = mapped_column(String(32), nullable=False, default=utcnow_iso)


# ---- P3：Webhook / 事务 Outbox ----


class WebhookEndpoint(Base):
    __tablename__ = "webhook_endpoints"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    secret: Mapped[str] = mapped_column(String(128), nullable=False)
    events_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False, default=utcnow_iso)
    updated_at: Mapped[str] = mapped_column(String(32), nullable=False, default=utcnow_iso)


class EventOutbox(Base):
    __tablename__ = "event_outbox"
    __table_args__ = (
        Index("idx_outbox_status_available", "status", "available_at"),
        Index("idx_outbox_resource", "resource_type", "resource_id"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    resource_type: Mapped[str] = mapped_column(String(32), nullable=False)
    resource_id: Mapped[str] = mapped_column(String(32), nullable=False)
    api_key_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    available_at: Mapped[str] = mapped_column(String(32), nullable=False, default=utcnow_iso)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False, default=utcnow_iso)
    delivered_at: Mapped[str | None] = mapped_column(String(32), nullable=True)


class WebhookDelivery(Base):
    __tablename__ = "webhook_deliveries"
    __table_args__ = (
        Index("idx_webhook_delivery_status", "status", "next_retry_at"),
        Index("idx_webhook_delivery_event", "event_id"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    endpoint_id: Mapped[str] = mapped_column(String(32), nullable=False)
    event_id: Mapped[str] = mapped_column(String(32), nullable=False)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    next_retry_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    response_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False, default=utcnow_iso)
    updated_at: Mapped[str] = mapped_column(String(32), nullable=False, default=utcnow_iso)


# ---- P7：模型调用日志 ----


class ModelCallLog(Base):
    """单次模型调用的摘要日志（P7 §5.7）。"""

    __tablename__ = "model_call_log"
    __table_args__ = (
        Index("idx_call_log_ts", "ts_started"),
        Index("idx_call_log_run", "run_id"),
        Index("idx_call_log_registry_status", "registry_key", "status"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    call_id: Mapped[str] = mapped_column(String(32), nullable=False, unique=True)
    ts_queued: Mapped[str] = mapped_column(String(32), nullable=False, default=utcnow_iso)
    ts_started: Mapped[str | None] = mapped_column(String(32), nullable=True)
    ts_finished: Mapped[str | None] = mapped_column(String(32), nullable=True)
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="system")
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=2)
    request_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    message_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    task_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    run_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    agent_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    api_key_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    subject: Mapped[str | None] = mapped_column(String(128), nullable=True)
    estimated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    cost_amount: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    target: Mapped[str] = mapped_column(String(64), nullable=False)
    registry_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    provider_key: Mapped[str] = mapped_column(String(64), nullable=False)
    model_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    op: Mapped[str] = mapped_column(String(16), nullable=False, default="chat")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="ok")
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    error_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    queue_wait_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    ttft_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    prompt_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tokens_per_sec: Mapped[float | None] = mapped_column(Float, nullable=True)
    batch_size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    prompt_preview: Mapped[str] = mapped_column(Text, nullable=False, default="")
    output_preview: Mapped[str] = mapped_column(Text, nullable=False, default="")
    options_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    detail_ref: Mapped[str | None] = mapped_column(String(255), nullable=True)


# ---- P7：批处理台账 ----


class BatchItem(Base):
    """批处理条目台账（P7 §6.5）。断点真相源。"""

    __tablename__ = "batch_items"
    __table_args__ = (
        Index("idx_batch_items_task_status", "task_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    task_id: Mapped[str] = mapped_column(String(32), ForeignKey("tasks.id"), nullable=False)
    item_key: Mapped[str] = mapped_column(String(256), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    output_json: Mapped[str] = mapped_column(Text, nullable=False, default="")
    error: Mapped[str] = mapped_column(Text, nullable=False, default="")
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False, default=utcnow_iso)
    updated_at: Mapped[str] = mapped_column(String(32), nullable=False, default=utcnow_iso)


# ---- P7：持久化时间表 ----


class Schedule(Base):
    """持久化时间表（P7 §6.8）。APScheduler 只作定时器。"""

    __tablename__ = "schedules"
    __table_args__ = (
        Index("idx_schedules_status", "status"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    # 触发目标：agent_id 或 workflow_id 二选一（P10：编排也可被周期调度）
    agent_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    workflow_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    config_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    cron: Mapped[str] = mapped_column(String(64), nullable=False)
    window_start: Mapped[str | None] = mapped_column(String(8), nullable=True)
    window_end: Mapped[str | None] = mapped_column(String(8), nullable=True)
    timezone: Mapped[str] = mapped_column(String(64), nullable=False, default="Asia/Shanghai")
    # 重叠策略：skip（上一运行未结束则跳过）| queue（排队执行）
    overlap_policy: Mapped[str] = mapped_column(String(16), nullable=False, default="skip")
    # 注：tier/priority/timeout_s 只对 agent_id 计划生效，workflow 计划忽略
    tier: Mapped[str] = mapped_column(String(16), nullable=False, default="scheduled")
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    timeout_s: Mapped[int] = mapped_column(Integer, nullable=False, default=600)
    input_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="manual")
    next_run_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    last_run_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # 最近一次触发的运行：agent 计划写 Task.id，workflow 计划写 WorkflowRun.id
    last_run_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # "task" 或 "workflow"，与 last_run_id 配对判断重叠
    last_run_type: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # legacy：保留 last_task_id 兼容旧前端
    last_task_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False, default=utcnow_iso)
    updated_at: Mapped[str] = mapped_column(String(32), nullable=False, default=utcnow_iso)


# ---- P7：Agent 配置实例 ----


class AgentConfig(Base):
    """同一 Agent 的一套配置实例（P7 §6.4）。"""

    __tablename__ = "agent_configs"
    __table_args__ = (
        Index("idx_agent_configs_agent", "agent_id"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    key: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    agent_id: Mapped[str] = mapped_column(String(64), nullable=False)
    provider: Mapped[str] = mapped_column(String(32), nullable=False, default="builtin")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # P8：业务参数收敛为 params_json（由 AgentManifest.config_schema 描述）。
    # defaults_json / dataset_default 保留为兼容 fallback，新写入不再使用。
    params_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    defaults_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    model_overrides_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    # P9：schedule_json 已废弃（双轨遗留），ScheduleService 只从 schedules 表读取；
    # 保留列仅用于历史数据兼容，新配置不再写入此字段。
    schedule_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    tier: Mapped[str] = mapped_column(String(16), nullable=False, default="scheduled")
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    timeout_s: Mapped[int] = mapped_column(Integer, nullable=False, default=600)
    dataset_default: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    created_at: Mapped[str] = mapped_column(String(32), nullable=False, default=utcnow_iso)
    updated_at: Mapped[str] = mapped_column(String(32), nullable=False, default=utcnow_iso)


# ---- P7：Prompt 资产 ----


class PromptAsset(Base):
    """可版本化的 Prompt（P7 §7）。"""

    __tablename__ = "prompts"
    __table_args__ = (
        Index("idx_prompts_agent", "agent_id"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    key: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    agent_id: Mapped[str] = mapped_column(String(64), nullable=True)
    template: Mapped[str] = mapped_column(Text, nullable=False)
    variables_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    tags: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    created_at: Mapped[str] = mapped_column(String(32), nullable=False, default=utcnow_iso)
    updated_at: Mapped[str] = mapped_column(String(32), nullable=False, default=utcnow_iso)


class PromptVersion(Base):
    """Prompt 历史版本快照（P1-7）：更新/回滚时写入，供 diff 与回滚。"""

    __tablename__ = "prompt_versions"
    __table_args__ = (
        Index("idx_prompt_versions_prompt", "prompt_id"),
        UniqueConstraint("prompt_id", "version", name="uq_prompt_versions"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    prompt_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("prompts.id"), nullable=False
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    template: Mapped[str] = mapped_column(Text, nullable=False)
    variables_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    tags: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    created_at: Mapped[str] = mapped_column(String(32), nullable=False, default=utcnow_iso)


# ---- P8：编排（轻量顺序 Workflow，不引入流程引擎） ----


class Workflow(Base):
    """编排定义（docs/08-规划/P8 §7.2）。"""

    __tablename__ = "workflows"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    key: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # 失败策略：stop（任一步失败即停）| continue（跳过失败步继续）
    on_failure: Mapped[str] = mapped_column(String(16), nullable=False, default="stop")
    timeout_s: Mapped[int] = mapped_column(Integer, nullable=False, default=1800)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False, default=utcnow_iso)
    updated_at: Mapped[str] = mapped_column(String(32), nullable=False, default=utcnow_iso)


class WorkflowStep(Base):
    """编排步骤：顺序执行，支持条件跳过与数据映射。"""

    __tablename__ = "workflow_steps"
    __table_args__ = (
        Index("idx_workflow_steps_wf", "workflow_id"),
        UniqueConstraint("workflow_id", "seq", name="uq_workflow_steps_seq"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    workflow_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("workflows.id"), nullable=False
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    # P8：步骤类型：agent（调用 Agent）| python（内联代码）
    step_type: Mapped[str] = mapped_column(String(16), nullable=False, default="agent")
    # python 步骤为空字符串（保持列 NOT NULL，便于唯一约束与兼容）
    agent_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    # python 步骤代码；agent 步骤为 NULL
    code: Mapped[str | None] = mapped_column(Text, nullable=True)
    config_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # JSON：{"<jsonpath>": <期望值>}，全部相等才执行该步
    condition_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    # JSON：{本步输入字段: "$.input.x" | "$.steps.0.output.y" | 字面量}
    input_map_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    # JSON：步骤级业务参数，覆盖 config_id 同名参数
    params_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    # JSON：步骤级模型覆盖（model_overrides），透传到任务
    model_overrides_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False, default=utcnow_iso)


class WorkflowRun(Base):
    """编排运行实例（P1：链状态落库，进程重启后可查历史）。

    不设外键：编排删除后历史运行仍保留。started_at / finished_at 存 UTC ISO，
    对外序列化时转 epoch 秒，保持与前端契约一致。
    """

    __tablename__ = "workflow_runs"
    __table_args__ = (
        Index("idx_workflow_runs_wf", "workflow_id"),
        Index(
            "uq_workflow_runs_api_idempotency",
            "api_key_id",
            "idempotency_key",
            unique=True,
        ),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    workflow_id: Mapped[str] = mapped_column(String(32), nullable=False)
    workflow_name: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="running")
    input_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    # JSON 数组：[{seq, agent_id, status, task_id}]
    steps_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[str] = mapped_column(String(32), nullable=False, default=utcnow_iso)
    finished_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # P2：当前步骤、租约/心跳与取消
    current_step_seq: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    lease_owner: Mapped[str | None] = mapped_column(String(128), nullable=True)
    lease_expires_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    heartbeat_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    api_key_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(160), nullable=True)


class WorkflowStepRun(Base):
    """WorkflowRun 中单个步骤的执行记录（P2-3）。

    独立成表，避免 steps_json 无限膨胀；失败步重试与恢复以此为准。
    """

    __tablename__ = "workflow_step_runs"
    __table_args__ = (
        Index("idx_workflow_step_runs_run", "workflow_run_id"),
        UniqueConstraint("workflow_run_id", "seq", name="uq_workflow_step_runs_seq"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    workflow_run_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("workflow_runs.id"), nullable=False
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    step_type: Mapped[str] = mapped_column(String(16), nullable=False, default="agent")
    agent_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    task_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    input_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    output_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    started_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    finished_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


# ---- P4：路由评测与配置版本 ----


class RouteEvaluationSet(Base):
    __tablename__ = "route_evaluation_sets"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    task: Mapped[str] = mapped_column(String(64), nullable=False, default="general_chat")
    sample_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    source: Mapped[str] = mapped_column(String(32), nullable=False, default="manual")
    created_at: Mapped[str] = mapped_column(String(32), nullable=False, default=utcnow_iso)


class RouteEvaluationSample(Base):
    __tablename__ = "route_evaluation_samples"
    __table_args__ = (Index("idx_eval_samples_set", "evaluation_set_id"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    evaluation_set_id: Mapped[str] = mapped_column(String(32), nullable=False)
    input_text: Mapped[str] = mapped_column(Text, nullable=False)
    expected_label: Mapped[str] = mapped_column(String(64), nullable=False)
    tags_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    source: Mapped[str] = mapped_column(String(32), nullable=False, default="import")


class RouteEvaluationRun(Base):
    __tablename__ = "route_evaluation_runs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    evaluation_set_id: Mapped[str] = mapped_column(String(32), nullable=False)
    config_version_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="running")
    metrics_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    results_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    created_at: Mapped[str] = mapped_column(String(32), nullable=False, default=utcnow_iso)
    finished_at: Mapped[str | None] = mapped_column(String(32), nullable=True)


class RouterConfigVersion(Base):
    __tablename__ = "router_config_versions"
    # P4 A8：全局版本号唯一，防止并发写入时两个请求拿到相同 MAX+1
    __table_args__ = (
        UniqueConstraint("version", name="uq_router_config_versions_version"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    snapshot_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    diff_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    operator: Mapped[str] = mapped_column(String(128), nullable=False, default="admin")
    source: Mapped[str] = mapped_column(String(32), nullable=False, default="manual")
    created_at: Mapped[str] = mapped_column(String(32), nullable=False, default=utcnow_iso)


class RouterShadowLog(Base):
    __tablename__ = "router_shadow_log"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    task: Mapped[str] = mapped_column(String(64), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    candidate_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    stable_result_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    candidate_result_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    created_at: Mapped[str] = mapped_column(String(32), nullable=False, default=utcnow_iso)


class RouterRolloutRule(Base):
    __tablename__ = "router_rollout_rules"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    task: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    mode: Mapped[str] = mapped_column(String(16), nullable=False, default="stable")
    candidate_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    percentage: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_at: Mapped[str] = mapped_column(String(32), nullable=False, default=utcnow_iso)


# ---- FTS5 虚拟表（第 12 张表，由迁移创建，ORM 不映射） ----
# text 列存的是分词后的空格分隔 token 串（见 app/infra/tokenize.py），不是原文；
# FTS5 默认 unicode61 会把整段连续汉字视为单个 token，因此必须预先分词入库。
# 写入/删除由 repo.replace_document_chunks / delete_document 显式同步，不再使用触发器。
FTS5_CREATE_SQL = (
    "CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(chunk_id UNINDEXED, text)"
)

FTS5_DROP_SQL = (
    "DROP TRIGGER IF EXISTS chunks_au",
    "DROP TRIGGER IF EXISTS chunks_ad",
    "DROP TRIGGER IF EXISTS chunks_ai",
    "DROP TABLE IF EXISTS chunks_fts",
)
