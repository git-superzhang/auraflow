"""Agent SDK（P8 重构版）。

内部包，对外导出 AgentManifest、BaseAgent、AgentDeps、RunContext、AgentRegistry、
BatchAgent、BatchRunner 等公共接口。业务 Agent 子包与外部调用方统一从本包导入。
"""

from __future__ import annotations

from app.domain.agents._sdk.base import (
    AgentDeps,
    AgentManifest,
    AgentSpec,
    ArtifactRef,
    ArtifactStore,
    BaseAgent,
    CheckpointStore,
    DocumentStore,
    EmbeddingService,
    EventEmitter,
    ExecutionMode,
    ModelGateway,
    Plan,
    ResourceClass,
    ResourceLevel,
    RunContext,
    SearchService,
    StepPlan,
    ToolResult,
    ToolRunner,
)
from app.domain.agents._sdk._batch_base import BatchAgent
from app.domain.agents._sdk.batch import BatchConfig, BatchRunner, BatchSummary
from app.domain.agents._sdk.registry import AgentRegistry, UnknownAgentError


__all__ = [
    "AgentDeps",
    "AgentManifest",
    "AgentRegistry",
    "AgentSpec",
    "ArtifactRef",
    "ArtifactStore",
    "BaseAgent",
    "BatchAgent",
    "BatchConfig",
    "BatchRunner",
    "BatchSummary",
    "CheckpointStore",
    "DocumentStore",
    "EmbeddingService",
    "EventEmitter",
    "ExecutionMode",
    "ModelGateway",
    "Plan",
    "ResourceClass",
    "ResourceLevel",
    "RunContext",
    "SearchService",
    "StepPlan",
    "ToolResult",
    "ToolRunner",
    "UnknownAgentError",
]
