"""Task 契约模型（docs/04-接口/API.md §6）。"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

QueueTier = Literal["interactive", "background", "scheduled"]


class TaskCreateRequest(BaseModel):
    """创建异步任务请求（P8：agent_id 单任务 / workflow_id 编排 二选一）。"""

    agent_id: str | None = Field(default=None, min_length=1)
    workflow_id: str | None = None
    input: dict[str, Any] = Field(default_factory=dict)
    tier: QueueTier = "background"
    scheduled_at: str | None = None
    timeout_s: int = Field(default=600, ge=1)
    # P1：从 Agent 配置实例创建任务时，先合并该配置的业务参数
    config_id: str | None = None

    @model_validator(mode="after")
    def _check_scheduled(self) -> "TaskCreateRequest":
        if not self.agent_id and not self.workflow_id:
            raise ValueError("agent_id 与 workflow_id 至少提供一个")
        if self.workflow_id and self.agent_id:
            raise ValueError("workflow_id 编排任务不能同时指定 agent_id")
        if self.tier == "scheduled" and not self.scheduled_at:
            raise ValueError("tier=scheduled 时 scheduled_at 必填")
        return self


class TaskCreateResponse(BaseModel):
    """创建任务响应。"""

    task_id: str
    status: str
    tier: str
    created_at: str
