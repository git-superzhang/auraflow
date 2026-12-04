"""显式工具 Agent：只有指定 allowed_tools 时才进入多轮工具循环。"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from app.domain.agents._sdk.base import AgentManifest, ResourceLevel
from app.domain.agents.base import AgentDeps, BaseAgent, ExecutionMode, Plan, RunContext, StepPlan
from app.domain.agents.tool_chat.config import CATEGORY, CONFIG_DEFAULTS, CONFIG_SCHEMA
from app.domain.agents.tool_runtime import (
    ToolBudget,
    ToolContext,
    ToolRegistry,
    http_tool,
    run_tool_agent,
)
from app.db.repo import json_loads
from app.infra.model_types import Message


class ToolChatInput(BaseModel):
    content: str = Field(min_length=1)
    history: list[Message] = Field(default_factory=list)
    model: str | None = None
    allowed_tools: list[str] = Field(default_factory=list)
    max_iterations: int | None = Field(default=None, ge=1, le=20)
    max_model_calls: int | None = Field(default=None, ge=1, le=40)
    max_tokens: int | None = Field(default=None, ge=0)
    max_amount: float | None = Field(default=None, ge=0)
    max_duration_s: float | None = Field(default=None, ge=1, le=3600)
    system_prompt: str | None = None
    prompt_id: str | None = None
    prompt_version: int | None = Field(default=None, ge=1)


class ToolChatOutput(BaseModel):
    text: str
    usage: dict[str, Any] = Field(default_factory=dict)
    tool_audit: list[dict[str, Any]] = Field(default_factory=list)
    prompt_id: str | None = None
    prompt_version: int | None = None


MANIFEST = AgentManifest(
    name="tool_chat",
    version="0.1.0",
    description="显式授权的 HTTP 工具多轮 Agent；默认无工具，不改变普通聊天行为",
    category=CATEGORY,
    config_schema=CONFIG_SCHEMA,
    config_defaults=CONFIG_DEFAULTS,
    input_schema=ToolChatInput,
    output_schema=ToolChatOutput,
    execution_mode=ExecutionMode.ASYNC,
    default_model_profile="general",
    allow_cloud=True,
    estimated_duration_ms=30_000,
    resource_level=ResourceLevel.MEDIUM,
    resource_class="model",
    roles_used=["general"],
)


class ToolChatAgent(BaseAgent):
    spec = MANIFEST

    async def plan(self, payload: BaseModel) -> Plan:
        return Plan(steps=[StepPlan(name="tool_loop", description="模型与授权工具多轮执行")])

    async def run(self, payload: BaseModel, ctx: RunContext) -> ToolChatOutput:
        assert isinstance(payload, ToolChatInput)
        registry = ToolRegistry()
        registry.register(
            "http",
            http_tool,
            {
                "type": "object",
                "description": "发起 GET/POST HTTP 请求；默认阻断私网与保留地址",
                "properties": {
                    "url": {"type": "string"},
                    "method": {"type": "string", "enum": ["GET", "POST"], "default": "GET"},
                    "body": {"type": ["object", "string", "null"]},
                },
                "required": ["url"],
                "additionalProperties": False,
            },
        )
        server_config = await self._load_server_config(ctx)
        # 管理员配置是上限；请求只能在该集合内进一步收窄，不能自行提权。
        configured_tools = server_config.get("allowed_tools") or []
        allowed = set(payload.allowed_tools) & {str(item) for item in configured_tools}
        unknown = set(payload.allowed_tools) - {"http"}
        if unknown:
            from app.api.errors import ApiError

            raise ApiError("tool_not_allowed", message=f"未授权或未知工具: {', '.join(sorted(unknown))}")

        prompt_id, prompt_version, system = await self._resolve_prompt(payload)
        await self._bind_prompt_to_run(ctx, prompt_id, prompt_version)
        messages = [Message(role="system", content=system)]
        messages.extend(payload.history[-6:])
        messages.append(Message(role="user", content=payload.content))
        tool_ctx = ToolContext(
            run_id=ctx.run_id,
            task_id=ctx.task_id,
            api_key_id=getattr(ctx, "api_key_id", None),
            allowed_tools=allowed,
            allow_private_network=bool(server_config.get("allow_private_network", False)),
        )
        server_tokens = int(server_config.get("max_tokens") or 200_000)
        requested_tokens = 200_000 if payload.max_tokens is None else payload.max_tokens
        token_cap = server_tokens if requested_tokens <= 0 else min(requested_tokens, server_tokens)
        server_amount = float(server_config.get("max_amount") or 0.0)
        requested_amount = float(payload.max_amount or 0.0)
        if server_amount > 0:
            amount_cap = server_amount if requested_amount <= 0 else min(requested_amount, server_amount)
        else:
            amount_cap = requested_amount
        budget = ToolBudget(
            max_iterations=min(payload.max_iterations or 6, int(server_config.get("max_iterations", 6))),
            max_model_calls=min(payload.max_model_calls or 12, int(server_config.get("max_model_calls", 12))),
            max_tokens=token_cap,
            max_amount=amount_cap,
            max_duration_s=min(
                payload.max_duration_s or 600.0,
                float(server_config.get("max_duration_s") or 600.0),
            ),
        )
        text, _messages, usage = await run_tool_agent(
            self.deps.model_gateway,
            payload.model or "general",
            messages,
            registry,
            tool_ctx,
            budget=budget,
        )
        await ctx.emit(
            "tool_audit",
            {"run_id": ctx.run_id, "tools": tool_ctx.audit, "usage": usage},
        )
        return ToolChatOutput(
            text=text,
            usage=usage,
            tool_audit=tool_ctx.audit,
            prompt_id=prompt_id,
            prompt_version=prompt_version,
        )

    @staticmethod
    async def _load_server_config(ctx: RunContext) -> dict[str, Any]:
        """读取管理员 AgentConfig 实例；请求 input 不能修改内网放行策略。"""
        if not ctx.task_id:
            return {}
        from app.db import repo

        task = await repo.get_task(ctx.task_id)
        if task is None or not task.agent_config_id:
            return {}
        config = await repo.get_agent_config(task.agent_config_id)
        if config is None:
            return {}
        return json_loads(config.params_json or config.defaults_json or "{}", {})

    @staticmethod
    async def _bind_prompt_to_run(
        ctx: RunContext, prompt_id: str | None, prompt_version: int | None
    ) -> None:
        if not ctx.task_id or not prompt_id or prompt_version is None:
            return
        from app.db import repo

        await repo.update_task(
            ctx.task_id, prompt_id=prompt_id, prompt_version=prompt_version
        )

    async def _resolve_prompt(self, payload: ToolChatInput) -> tuple[str | None, int | None, str]:
        """可选绑定 PromptVersion；未配置时使用请求内 system prompt。"""
        prompt_id = payload.prompt_id or None
        if not prompt_id:
            return None, None, payload.system_prompt or "你是严谨的工具调用助手。"
        from sqlalchemy import select

        from app.api.errors import ApiError
        from app.db.models import PromptVersion
        from app.db.session import get_session_factory

        async with get_session_factory()() as session:
            statement = select(PromptVersion).where(PromptVersion.prompt_id == prompt_id)
            if payload.prompt_version is not None:
                statement = statement.where(PromptVersion.version == payload.prompt_version)
            else:
                statement = statement.order_by(PromptVersion.version.desc()).limit(1)
            version = (await session.execute(statement)).scalar_one_or_none()
        if version is None:
            raise ApiError("not_found", message="指定的 Prompt 版本不存在")
        return prompt_id, int(version.version), version.template.replace("{input}", payload.content)


def create_agent(deps: AgentDeps) -> BaseAgent:
    return ToolChatAgent(deps)
