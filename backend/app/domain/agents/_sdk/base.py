"""Agent SDK 基类与依赖契约（P8 重构版）。

Agent 只依赖本文件的抽象接口与 Pydantic，不 import FastAPI/SQLAlchemy。
AgentManifest 在 AgentSpec 基础上扩展 config_schema / config_defaults / category。
"""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass
from enum import Enum
from typing import Any, ClassVar, Protocol

from pydantic import BaseModel, Field

from app.infra.model_types import Message, ModelOutput, TokenDelta  # noqa: F401  (复用契约类型)


class ExecutionMode(str, Enum):
    SYNC = "sync"
    ASYNC = "async"
    BOTH = "both"


class ResourceLevel(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class ResourceClass(str, Enum):
    """资源槽位分类。"""
    MODEL = "model"
    IO = "io"
    CPU = "cpu"


class AgentSpec(BaseModel):
    """Agent 元数据声明（P7 原始版本，保留向后兼容）。"""

    name: str
    version: str
    description: str
    input_schema: type[BaseModel]
    output_schema: type[BaseModel]
    execution_mode: ExecutionMode
    default_model_profile: str
    allow_cloud: bool = False
    estimated_duration_ms: int
    resource_level: ResourceLevel
    resource_class: ResourceClass = ResourceClass.MODEL
    supports_batch: bool = False
    roles_used: list[str] = Field(default_factory=list)
    provider: str = "builtin"
    min_interval_s: int = 0


class AgentManifest(AgentSpec):
    """Agent 声明式清单（P8 扩展）。

    在 AgentSpec 基础上新增：
    - category：Agent 分类（chat / batch / system / adapter）
    - config_schema：描述 params 的 JSON Schema（驱动前端通用表单）
    - config_defaults：params 默认值
    """

    category: str = "batch"
    config_schema: dict[str, Any] = Field(default_factory=dict)
    config_defaults: dict[str, Any] = Field(default_factory=dict)


class StepPlan(BaseModel):
    name: str
    description: str = ""
    retryable: bool = True


class Plan(BaseModel):
    steps: list[StepPlan] = Field(default_factory=list)


# ---- 抽象依赖（Protocol） ----


class ModelGateway(Protocol):
    async def complete(
        self, profile: str, messages: list[Message], *, json: bool = False, timeout_s: float = 60.0
    ) -> ModelOutput: ...

    async def stream(
        self, profile: str, messages: list[Message], *, timeout_s: float = 60.0
    ) -> AsyncIterator[TokenDelta]: ...

    async def ensure_loaded(self, profile: str) -> None: ...

    async def unload(self, profile: str) -> None: ...

    def token_stats(self) -> dict[str, int]: ...


class SearchService(Protocol):
    async def search(self, queries: list[str], *, limit: int = 5) -> list[Any]: ...


class EmbeddingService(Protocol):
    async def embed(self, texts: list[str], *, model: str | None = None) -> list[list[float]]: ...


class EventEmitter(Protocol):
    async def emit(
        self, scope: str, scope_id: str, event_type: str, payload: dict
    ) -> int: ...


class CheckpointStore(Protocol):
    async def save(self, run_id: str, step_name: str, data: dict) -> str: ...

    async def load(self, run_id: str) -> dict | None: ...


class ToolResult(BaseModel):
    ok: bool
    data: Any = None
    error: str | None = None


class ToolRunner(Protocol):
    async def run(self, tool: str, args: dict, *, timeout_s: float = 30.0) -> ToolResult: ...


class ArtifactRef(BaseModel):
    artifact_id: str
    kind: str
    content_hash: str
    storage_path: str


class ArtifactStore(Protocol):
    async def save(
        self, run_id: str, kind: str, content: bytes | str, meta: dict
    ) -> ArtifactRef: ...

    async def load(self, artifact_id: str) -> bytes: ...

    async def list(self, run_id: str) -> list[ArtifactRef]: ...


class DocumentStore(Protocol):
    """文档/分块持久化抽象（知识库 Agent 使用，避免直连 DB）。"""

    async def get_document(self, document_id: str) -> Any: ...

    async def update_document(self, document_id: str, **fields: Any) -> None: ...

    async def find_by_hash(self, content_hash: str) -> Any: ...

    async def replace_chunks(
        self,
        document_id: str,
        chunks: list[Any],
        vectors: list[list[float]],
        embedding_model: str,
    ) -> int: ...


@dataclass
class AgentDeps:
    """Agent 依赖注入容器。"""

    model_gateway: ModelGateway
    router_service: Any = None
    search_service: SearchService | None = None
    embedding_service: EmbeddingService | None = None
    event_emitter: EventEmitter | None = None
    checkpoint_store: CheckpointStore | None = None
    artifact_store: ArtifactStore | None = None
    tool_runner: ToolRunner | None = None
    document_store: DocumentStore | None = None
    fetch_service: Any = None
    clean_service: Any = None
    chunk_service: Any = None
    retrieval_service: Any = None


class RunContext:
    """运行上下文：取消信号、事件发射与断点。

    chat 消息流使用 `scope="message"`（scope_id=message_id）；后台任务使用
    默认的 `scope="run"`（scope_id=run_id）。
    """

    def __init__(
        self,
        run_id: str,
        task_id: str = "",
        timeout_s: float = 600.0,
        event_emitter: EventEmitter | None = None,
        checkpoint_store: CheckpointStore | None = None,
        *,
        scope: str = "run",
        scope_id: str | None = None,
    ) -> None:
        self.run_id = run_id
        self.task_id = task_id
        self.timeout_s = timeout_s
        self.cancel = asyncio.Event()
        self.task: asyncio.Task | None = None
        self.scope = scope
        self.scope_id = scope_id or run_id
        self._emitter = event_emitter
        self._checkpoints = checkpoint_store

    @property
    def cancelled(self) -> bool:
        return self.cancel.is_set()

    async def emit(self, event_type: str, payload: dict) -> None:
        if self._emitter is not None:
            await self._emitter.emit(self.scope, self.scope_id, event_type, payload)

    async def checkpoint(self, step_name: str, data: dict) -> None:
        if self._checkpoints is not None:
            await self._checkpoints.save(self.run_id, step_name, data)


# 兼容导出：ConfigMissingError 实际定义在 domain 公共模块，Agent 与 Skill 共享同一类型
from app.domain.config_errors import ConfigMissingError  # noqa: F401


def require_config(payload: Any, field: str, label: str) -> Any:
    """从入参（已合并配置实例 params）读取必填配置；缺失时抛 ConfigMissingError。"""
    value = payload.get(field) if isinstance(payload, dict) else getattr(payload, field, None)
    if value in (None, "", []):
        raise ConfigMissingError(
            f"未配置{label}：请在 Agent 配置实例或编排步骤参数中填写 `{field}`"
        )
    return value


class BaseAgent(ABC):
    """Agent 抽象基类。"""

    spec: ClassVar[AgentManifest]  # P8: 改为 AgentManifest（兼容 AgentSpec 父类）

    def __init__(self, deps: AgentDeps) -> None:
        self.deps = deps

    async def validate_input(self, payload: dict) -> BaseModel:
        """dict → input_schema 实例；非法抛 ValidationError。

        通用实现：绝大多数 Agent 无需重写，直接用 SPEC.input_schema 校验。
        """
        schema = self.spec.input_schema
        if isinstance(payload, schema):
            return payload
        return schema(**payload)

    @abstractmethod
    async def plan(self, payload: BaseModel) -> Plan:
        """产出步骤列表。"""

    @abstractmethod
    async def run(self, payload: BaseModel, ctx: RunContext) -> BaseModel:
        """执行并返回 output_schema 实例。"""

    async def run_stream(
        self, payload: BaseModel, ctx: RunContext
    ) -> AsyncIterator[dict]:
        """流式执行（默认包装 run，单次产出结果事件）。"""
        result = await self.run(payload, ctx)
        yield {"event_type": "artifact_created", "payload": result.model_dump()}

    async def checkpoint(self, ctx: RunContext) -> dict | None:
        return None

    async def recover(self, checkpoint: dict, ctx: RunContext) -> BaseModel:
        raise NotImplementedError(f"{self.spec.name} 不支持恢复")
