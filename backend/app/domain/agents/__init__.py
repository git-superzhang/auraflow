"""Agent 包（P8 重构版，统一入口）。

内部实现已迁移至 `_sdk/`，本文件从 SDK 重导出所有公共接口，保持
`from app.domain.agents import AgentDeps, create_registry` 等调用不变。
"""

from __future__ import annotations

from app.domain.agents._sdk import (
    AgentDeps,
    AgentManifest,
    AgentRegistry,
    AgentSpec,
    ArtifactRef,
    ArtifactStore,
    BaseAgent,
    BatchAgent,
    BatchConfig,
    BatchRunner,
    BatchSummary,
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
    UnknownAgentError,
)


def create_registry() -> AgentRegistry:
    """创建并完成一次文件系统扫描的注册表。"""
    registry = AgentRegistry()
    registry.discover()
    return registry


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
    "create_registry",
]
