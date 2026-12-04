"""web_search_agent：批量联网搜索 Agent（P7 §7 web_search）。

对批量查询并发执行联网搜索，产出引用丰富的报告。
"""

from __future__ import annotations

from app.domain.agents._sdk.base import AgentManifest, require_config
from app.domain.agents.web_search.config import CATEGORY, CONFIG_DEFAULTS, CONFIG_SCHEMA

import json
import time
from collections.abc import AsyncIterator
from typing import Any

from pydantic import BaseModel, Field

from app.domain.agents._batch_agent_base import BatchAgent
from app.domain.agents.base import (
    AgentDeps,
    BaseAgent,
    ExecutionMode,
    Plan,
    ResourceClass,
    ResourceLevel,
    RunContext,
    StepPlan,
)
from app.domain.skills.web_search import WebSearchSkill
from app.infra.model_types import Message
from app.infra.providers.base import ModelNotConfigured
from app.infra.search import SearxNGProvider


class WebSearchInput(BaseModel):
    queries: list[str] = Field(min_length=1, description="要搜索的查询列表")
    max_rounds: int = Field(default=1, ge=1, le=3)
    synthesize: bool = Field(default=True, description="是否合成回答")
    model: str | None = Field(
        default=None,
        description="合成模型（可选）：角色锚点 fast/general/reasoning/cloud 或 registry key；留空使用 general",
    )
    searxng_base_url: str | None = Field(
        default=None, description="SearXNG 服务地址（必填，如 http://localhost:8080）"
    )


class WebSearchOutput(BaseModel):
    results: list[dict[str, Any]] = Field(default_factory=list)
    total_queries: int = 0
    total_evidences: int = 0


class WebSearchAgent(BaseAgent):
    """批量联网搜索 Agent。"""

    spec = AgentManifest(
        category=CATEGORY,
        config_schema=CONFIG_SCHEMA,
        config_defaults=CONFIG_DEFAULTS,
        name="web_search",
        version="0.1.0",
        description="批量联网搜索并合成带引用的回答",
        input_schema=WebSearchInput,
        output_schema=WebSearchOutput,
        execution_mode=ExecutionMode.ASYNC,
        default_model_profile="general",
        allow_cloud=True,
        estimated_duration_ms=300_000,
        resource_level=ResourceLevel.MEDIUM,
        resource_class=ResourceClass.IO,
        supports_batch=True,
        roles_used=["general"],
        provider="builtin",
        min_interval_s=60,
    )

    async def plan(self, payload: BaseModel) -> Plan:
        steps = [StepPlan(name="search", description="联网搜索 + 证据召回")]
        if payload.synthesize:
            steps.append(StepPlan(name="synthesize", description="合成带引用的回答"))
        return Plan(steps=steps)

    async def run(self, payload: BaseModel, ctx: RunContext) -> BaseModel:
        assert isinstance(payload, WebSearchInput)
        results: list[dict[str, Any]] = []

        # P8：搜索服务与模型全部来自配置，不使用全局默认
        provider = SearxNGProvider(
            base_url=require_config(payload, "searxng_base_url", "搜索服务地址")
        )
        skill = WebSearchSkill(
            self.deps,
            emit=lambda s, d: ctx.emit(s, d) if s == "debug" else None,
            cancelled=lambda: ctx.cancelled,
            search_provider=provider,
        )

        try:
            for query in payload.queries:
                if ctx.cancelled:
                    break
                try:
                    ws_result = await skill.run(
                        query, queries=[query], max_rounds=payload.max_rounds
                    )
                    item: dict[str, Any] = {
                        "query": query,
                        "evidences": len(ws_result.evidences),
                        "citations": ws_result.citations,
                        "degraded": ws_result.degraded,
                    }

                    if payload.synthesize and ws_result.evidences:
                        references = "\n\n".join(
                            f"[{i}] {e.text}"
                            for i, e in enumerate(ws_result.evidences, start=1)
                        )
                        messages = [
                            Message(
                                role="system",
                                content="你是联网问答助手，只依据资料回答，引用时在句末用 [编号] 标注。",
                            ),
                            Message(
                                role="user",
                                content=f"问题：{query}\n\n资料：\n{references}",
                            ),
                        ]
                        output = await self.deps.model_gateway.complete(
                            payload.model or "general",
                            messages,
                            timeout_s=90,
                        )
                        item["answer"] = output.text
                        item["answer_tokens"] = output.completion_tokens

                    results.append(item)
                except Exception as exc:  # noqa: BLE001
                    # 配置缺失必须冒泡，不能降级成单条错误被吞掉
                    from app.domain.config_errors import ConfigMissingError

                    if isinstance(exc, (ConfigMissingError, ModelNotConfigured)):
                        raise
                    results.append(
                        {
                            "query": query,
                            "evidences": 0,
                            "citations": [],
                            "error_type": type(exc).__name__,
                        }
                    )
        finally:
            await provider.aclose()

        return WebSearchOutput(
            results=results,
            total_queries=len(results),
            total_evidences=sum(r.get("evidences", 0) for r in results),
        )


SPEC = WebSearchAgent.spec
create_agent = WebSearchAgent


# P8：子包对外清单（registry 读取模块级 MANIFEST）
MANIFEST = SPEC
