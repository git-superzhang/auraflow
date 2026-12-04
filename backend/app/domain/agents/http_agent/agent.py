"""http_agent：外部 HTTP Agent Provider（P7 §6.3.2）。

允许 Agent 供给来源为外部 HTTP 服务（如云端 SaaS Agent）。
实现 AgentSpec + BaseAgent 接口，把调用透传到远端。
"""

from __future__ import annotations

from app.domain.agents._sdk.base import AgentManifest, require_config
from app.domain.agents.http_agent.config import CATEGORY, CONFIG_DEFAULTS, CONFIG_SCHEMA

import logging
from typing import Any

import httpx
from pydantic import BaseModel, Field

from app.domain.agents.base import (
    AgentDeps,
    BaseAgent,
    ExecutionMode,
    Plan,
    ResourceLevel,
    RunContext,
    StepPlan,
)

logger = logging.getLogger(__name__)


class HttpAgentInput(BaseModel):
    endpoint: str | None = Field(default=None, description="远端 Agent 的执行 URL（必填）")
    auth_token: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    timeout_s: float = Field(default=120.0)


class HttpAgentOutput(BaseModel):
    status: str
    result: dict[str, Any] = Field(default_factory=dict)
    duration_ms: int = 0


SPEC = AgentManifest(
    category=CATEGORY,
    config_schema=CONFIG_SCHEMA,
    config_defaults=CONFIG_DEFAULTS,
    name="http_agent",
    version="0.1.0",
    description="外部 HTTP 服务 Agent 适配器",
    input_schema=HttpAgentInput,
    output_schema=HttpAgentOutput,
    execution_mode=ExecutionMode.ASYNC,
    default_model_profile="general",
    allow_cloud=True,
    estimated_duration_ms=60_000,
    resource_level=ResourceLevel.LOW,
    resource_class="io",
    supports_batch=False,
    provider="http",
    min_interval_s=0,
)


class HttpAgent(BaseAgent):
    """外部 HTTP 服务 Agent 适配器。"""

    spec = SPEC

    async def plan(self, payload: BaseModel) -> Plan:
        return Plan(steps=[StepPlan(name="call_http", description="调用远端 Agent")])

    async def run(self, payload: BaseModel, ctx: RunContext) -> BaseModel:
        assert isinstance(payload, HttpAgentInput)
        endpoint = require_config(payload, "endpoint", "HTTP 服务地址")

        headers = {"Content-Type": "application/json"}
        if payload.auth_token:
            headers["Authorization"] = f"Bearer {payload.auth_token}"

        start = __import__("time").monotonic()
        async with httpx.AsyncClient(timeout=payload.timeout_s) as client:
            resp = await client.post(
                endpoint,
                json=payload.payload,
                headers=headers,
            )

        duration_ms = int((__import__("time").monotonic() - start) * 1000)
        result = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {"text": resp.text}

        return HttpAgentOutput(
            status="ok" if resp.is_success else "error",
            result=result,
            duration_ms=duration_ms,
        )


def create_agent(deps: AgentDeps) -> BaseAgent:
    return HttpAgent(deps)


# P8：子包对外清单（registry 读取模块级 MANIFEST）
MANIFEST = SPEC
