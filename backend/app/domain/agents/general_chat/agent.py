"""general_chat Agent：快路径直答 + 联网检索增强（P8）。

P7.5 改造：联网搜索管线抽成 WebSearchSkill，general_chat 调 Skill，
Agent 代码不再直接依赖 Fetch/Clean/Chunk/Retrieve。

- 快路径：chat 配置模型流式直答；
- 联网路径：路由判定 → WebSearchSkill（SearXNG → 抓取 → 清洗 → 分块 → BM25 Top2~3 召回 → chat 模型合成）；
  搜索前先发「正在联网核对…」占位，不阻塞首字。
  证据不足或检索失败时降级为本地直答（无引用），不硬拒绝。
"""

from __future__ import annotations

import logging
import time
from collections.abc import AsyncIterator
from typing import Literal

from pydantic import BaseModel, Field, PrivateAttr

from app.config import get_config
from app.domain.agents.base import (
    AgentDeps,
    BaseAgent,
    ExecutionMode,
    Plan,
    RunContext,
    StepPlan,
)
from app.domain.agents._sdk.base import AgentManifest, ResourceLevel
from app.domain.agents.general_chat.config import CONFIG_DEFAULTS, CONFIG_SCHEMA
from app.domain.pipeline.decision import SearchDecisionService
from app.domain.skills.web_search import WebSearchSkill
from app.infra.model_types import Message
from app.runtime_settings import get_runtime_settings
from app.schemas.chat import Citation
from app.schemas.router import RouterDecision

logger = logging.getLogger(__name__)

# 仅用于 SPEC 元信息与兜底；运行时模型选择以 RuntimeSettings 为准
_CFG = get_config()
_DEFAULT_FAST = _CFG.get("anchor.fast", "minicpm-think")

# 对外暴露的常量（chat.py / tests 引用）
PLACEHOLDER = "正在联网核对…"


def _debug(stage: str, message: str, **fields: object) -> dict:
    """构造可读调试事件；持久化后供调试页按阶段展示。"""
    return {
        "event_type": "debug",
        "payload": {"stage": stage, "message": message, **fields},
    }


_FAST_SYSTEM = "你是 AuraFlow 本地智能助手，回答简洁准确，使用中文。"

_SYNTH_SYSTEM = (
    "你是 AuraFlow 的联网问答助手。只能依据用户提供的资料回答，"
    "引用资料时在句末用 [编号] 标注来源；资料不足时明确说明，不要编造。"
)


class ChatInput(BaseModel):
    """通用对话输入。"""

    content: str = Field(min_length=1)
    search_mode: Literal["auto", "none", "force_search"] = "auto"
    history: list[Message] = Field(default_factory=list)
    model: str | None = Field(
        default=None,
        description="模型（可选）：角色锚点 chat/fast/general/reasoning/cloud 或 registry key；留空使用 chat",
    )
    prompt_id: str | None = Field(default=None, description="可选 Prompt 资产 ID")
    prompt_version: int | None = Field(default=None, ge=1, description="可选固定版本；留空使用最新版本")
    _prompt_template: str | None = PrivateAttr(default=None)


class ChatOutput(BaseModel):
    """通用对话输出。"""

    text: str
    citations: list[Citation] = Field(default_factory=list)
    search_mode: str = "none"


MANIFEST = AgentManifest(
    name="general_chat",
    version="0.1.0",
    description="通用对话：快路径直答 + 联网检索增强",
    category="chat",
    config_schema=CONFIG_SCHEMA,
    config_defaults=CONFIG_DEFAULTS,
    input_schema=ChatInput,
    output_schema=ChatOutput,
    execution_mode=ExecutionMode.BOTH,
    default_model_profile=_DEFAULT_FAST,
    allow_cloud=True,
    estimated_duration_ms=5_000,
    resource_level=ResourceLevel.LOW,
)


class GeneralChatAgent(BaseAgent):
    """通用对话 Agent。"""

    spec = MANIFEST

    def __init__(self, deps: AgentDeps) -> None:
        super().__init__(deps)
        router = getattr(deps, "router_service", None)
        if router is None:
            raise RuntimeError(
                "通用对话必须复用公共 RouterService：AgentDeps.router_service 未注入"
            )
        self.decision_service = SearchDecisionService(router)

    # ---- 生命周期 ----

    async def validate_input(self, payload: dict) -> BaseModel:
        return ChatInput.model_validate(payload)

    async def plan(self, payload: BaseModel) -> Plan:
        assert isinstance(payload, ChatInput)
        steps = [StepPlan(name="decide", description="判断是否需要联网")]
        if payload.search_mode == "force_search":
            steps.append(StepPlan(name="search", description="搜索、清洗与召回"))
            steps.append(StepPlan(name="synthesize", description="依据证据生成回答"))
        elif payload.search_mode == "auto":
            steps.extend(
                [
                    StepPlan(name="search", description="按需搜索、清洗与召回"),
                    StepPlan(name="synthesize", description="依据证据生成回答", retryable=False),
                ]
            )
        else:
            steps.append(StepPlan(name="answer", description="直接生成回答"))
        return Plan(steps=steps)

    async def run(self, payload: BaseModel, ctx: RunContext) -> BaseModel:
        assert isinstance(payload, ChatInput)
        text = ""
        citations: list[Citation] = []
        search_mode = "none"
        events = self.run_stream(payload, ctx)
        async for event in events:
            if event["event_type"] == "run_completed":
                result = event["payload"].get("result") or {}
                text = str(result.get("text", ""))
                citations = [Citation.model_validate(item) for item in event["payload"].get("citations", [])]
                search_mode = str(event["payload"].get("search_mode", "none"))
        return ChatOutput(text=text, citations=citations, search_mode=search_mode)

    # ---- 流式执行 ----

    async def run_stream(self, payload: BaseModel, ctx: RunContext) -> AsyncIterator[dict]:
        assert isinstance(payload, ChatInput)
        await self._bind_prompt(payload, ctx)
        decision = await self.decision_service.decide(
            payload.content,
            search_mode=payload.search_mode,
        )
        yield _debug(
            "decide",
            "需要联网" if decision.need_search else "无需联网",
            requested_mode=payload.search_mode,
            need_search=decision.need_search,
            label=decision.label.value if hasattr(decision.label, "value") else str(decision.label),
            confidence=round(decision.confidence, 3),
            reason=decision.reason,
            source=decision.source,
            queries=decision.rewritten_queries,
        )

        if not decision.need_search:
            async for event in self._fast_path(payload, ctx):
                yield event
            return

        async for event in self._search_path(payload, decision, ctx):
            yield event

    async def _fast_path(
        self, payload: ChatInput, ctx: RunContext
    ) -> AsyncIterator[dict]:
        async for event in self._direct_answer(payload, ctx, search_mode="none"):
            yield event

    async def _direct_answer(
        self, payload: ChatInput, ctx: RunContext, *, search_mode: str, degraded: bool = False
    ) -> AsyncIterator[dict]:
        """对话模型流式直答（无引用），供快路径与联网降级复用。"""
        settings = get_runtime_settings()
        model = payload.model or "chat"
        messages = self._base_messages(payload)
        parts: list[str] = []
        started = time.perf_counter()
        async for delta in self.deps.model_gateway.stream(
            model, messages, options_override=settings.inference_options()
        ):
            if ctx.cancelled:
                return
            if delta.thinking:
                yield {"event_type": "thinking_delta", "payload": {"delta": delta.thinking}}
            if not delta.delta:
                continue
            parts.append(delta.delta)
            yield {"event_type": "message_delta", "payload": {"delta": delta.delta}}

        text = "".join(parts)
        yield _debug(
            "answer",
            "本地直答完成",
            model=model,
            chars=len(text),
            ms=round((time.perf_counter() - started) * 1000),
        )
        yield self._completed(ctx, text, [], search_mode, degraded=degraded)

    async def _search_path(
        self, payload: ChatInput, decision: RouterDecision, ctx: RunContext
    ) -> AsyncIterator[dict]:
        # 占位先发，保证首字不被搜索管线阻塞
        yield {"event_type": "message_delta", "payload": {"delta": PLACEHOLDER}}

        queries = decision.rewritten_queries or [payload.content]
        yield {
            "event_type": "tool_called",
            "payload": {"run_id": ctx.run_id, "tool": "search", "args": {"queries": queries}},
        }

        try:
            evidences, citations = await self._collect_evidence(payload.content, queries, ctx)
        except Exception as exc:
            logger.warning(
                "chat_search_failed",
                extra={"event": "chat_search_failed", "error_type": type(exc).__name__},
            )
            yield {
                "event_type": "warning",
                "payload": {"code": "search_failed", "message": "联网检索失败，已降级为本地直答（无引用）"},
            }
            yield {
                "event_type": "message_delta",
                "payload": {"delta": "\n\n（联网检索失败，以下为本地回答，无引用来源。）\n\n"},
            }
            async for event in self._direct_answer(
                payload, ctx, search_mode="searched", degraded=True
            ):
                yield event
            return

        if ctx.cancelled:
            return

        if not evidences:
            yield {
                "event_type": "warning",
                "payload": {"code": "evidence_insufficient", "message": "资料不足，已降级为本地直答（无引用）"},
            }
            yield {
                "event_type": "message_delta",
                "payload": {"delta": "\n\n（未检索到足够可靠的联网资料，以下为本地回答，无引用来源。）\n\n"},
            }
            async for event in self._direct_answer(
                payload, ctx, search_mode="searched", degraded=True
            ):
                yield event
            return

        if ctx.cancelled:
            return

        parts: list[str] = []
        settings = get_runtime_settings()
        model = payload.model or "chat"
        started = time.perf_counter()
        async for delta in self.deps.model_gateway.stream(
            model,
            self._synthesis_messages(payload, evidences),
            options_override=settings.inference_options(),
        ):
            if ctx.cancelled:
                return
            if delta.thinking:
                yield {"event_type": "thinking_delta", "payload": {"delta": delta.thinking}}
            if not delta.delta:
                continue
            parts.append(delta.delta)
            yield {"event_type": "message_delta", "payload": {"delta": delta.delta}}

        text = "".join(parts)
        yield _debug(
            "synthesize",
            "依据证据合成完成",
            model=model,
            evidences=len(evidences),
            chars=len(text),
            citations=len(citations),
            ms=round((time.perf_counter() - started) * 1000),
        )
        yield self._completed(ctx, text, citations, "searched")

    # ---- 搜索管线（委托给 WebSearchSkill） ----

    async def _collect_evidence(
        self, query: str, queries: list[str], ctx: RunContext
    ) -> tuple[list[Any], list[Citation]]:
        """委托 WebSearchSkill 执行联网搜索管线。"""
        skill = WebSearchSkill(
            self.deps,
            emit=lambda s, d: ctx.emit(s, d) if s == "debug" else None,
            cancelled=lambda: ctx.cancelled,
        )
        result = await skill.run(query, queries=queries)
        citations = [Citation.model_validate(c) for c in result.citations]
        return result.evidences, citations

    # ---- 消息构造 ----

    async def _bind_prompt(self, payload: ChatInput, ctx: RunContext) -> None:
        """可选 Prompt 版本；未指定时保持原有硬编码系统提示。"""
        if not payload.prompt_id:
            return
        from sqlalchemy import select

        from app.api.errors import ApiError
        from app.db import repo
        from app.db.models import PromptVersion
        from app.db.session import get_session_factory

        async with get_session_factory()() as session:
            statement = select(PromptVersion).where(PromptVersion.prompt_id == payload.prompt_id)
            if payload.prompt_version is not None:
                statement = statement.where(PromptVersion.version == payload.prompt_version)
            else:
                statement = statement.order_by(PromptVersion.version.desc()).limit(1)
            row = (await session.execute(statement)).scalar_one_or_none()
        if row is None:
            raise ApiError("not_found", message="指定的 Prompt 版本不存在")
        payload.prompt_version = int(row.version)
        payload._prompt_template = row.template
        if ctx.task_id:
            await repo.update_task(
                ctx.task_id, prompt_id=payload.prompt_id, prompt_version=row.version
            )

    @staticmethod
    def _base_messages(payload: ChatInput) -> list[Message]:
        system = payload._prompt_template or _FAST_SYSTEM
        system = system.replace("{input}", payload.content)
        messages = [Message(role="system", content=system)]
        messages.extend(payload.history[-6:])
        messages.append(Message(role="user", content=payload.content))
        return messages

    @staticmethod
    def _synthesis_messages(payload: ChatInput, evidences: list[Any]) -> list[Message]:
        references = "\n\n".join(
            f"[{index}] {evidence.text}" for index, evidence in enumerate(evidences, start=1)
        )
        user = f"问题：{payload.content}\n\n资料：\n{references}"
        system = payload._prompt_template or _SYNTH_SYSTEM
        messages = [Message(role="system", content=system)]
        messages.extend(payload.history[-4:])
        messages.append(Message(role="user", content=user))
        return messages

    @staticmethod
    def _completed(
        ctx: RunContext,
        text: str,
        citations: list[Citation],
        search_mode: str,
        *,
        degraded: bool = False,
    ) -> dict:
        return {
            "event_type": "run_completed",
            "payload": {
                "run_id": ctx.run_id,
                "status": "succeeded",
                "result": {"text": text},
                "search_mode": search_mode,
                "degraded": degraded,
                "citations": [item.model_dump() for item in citations],
            },
        }


def create_agent(deps: AgentDeps) -> BaseAgent:
    """工厂函数（注册表约定）。"""
    return GeneralChatAgent(deps)
