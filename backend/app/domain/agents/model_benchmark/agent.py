"""model_benchmark_agent：模型基准测试（P7 §7 benchmark）。

对 registry 中的模型执行固定 prompt 集，测量延迟/Token/TPS，写入 model_call_log。
"""

from __future__ import annotations

from app.domain.agents._sdk.base import AgentManifest
from app.domain.agents.model_benchmark.config import CATEGORY, CONFIG_DEFAULTS, CONFIG_SCHEMA

import time
import uuid
from typing import Any

from pydantic import BaseModel, Field

from app.domain.agents._batch_agent_base import BatchAgent
from app.domain.agents.base import ExecutionMode, ResourceClass, ResourceLevel
from app.infra.gateway.context import CallContext, CallSource, Priority, use_call_context
from app.infra.model_types import Message
from app.infra.providers.base import ModelNotConfigured


class ModelBenchmarkInput(BaseModel):
    target_models: list[str] | None = Field(
        default=None,
        description=(
            "模型（可选）：角色锚点 fast/general/reasoning 或 registry key 列表；"
            "留空使用 fast/general/reasoning 三个锚点"
        ),
    )
    prompt_set: str = Field(default="standard", description="standard / reasoning / code")
    iterations: int = Field(default=3, ge=1, le=20, description="每个模型每 prompt 重复次数")
    timeout_s: float = Field(default=60.0)


class ModelBenchmarkOutput(BaseModel):
    model_key: str
    provider_key: str
    profile: str
    mean_latency_ms: float
    mean_tokens_per_sec: float
    mean_prompt_tokens: int
    mean_completion_tokens: int
    success_rate: float
    samples: int


# 固定 prompt 集（benchmark 可重复）
PROMPT_SETS: dict[str, list[str]] = {
    "standard": [
        "用一句话解释什么是向量数据库",
        "列出三种常见的排序算法及其时间复杂度",
        "为什么需要 HTTP 状态码 429（Too Many Requests）？",
    ],
    "reasoning": [
        "小明有 15 个苹果，给了小红 3 个，又买了 7 个，然后平均分给 4 个朋友，每人能分到几个？",
    ],
    "code": [
        "用 Python 写一个简单的异步 HTTP 客户端（httpx），10 行以内",
    ],
}


class ModelBenchmarkAgent(BatchAgent):
    spec = AgentManifest(
        category=CATEGORY,
        config_schema=CONFIG_SCHEMA,
        config_defaults=CONFIG_DEFAULTS,
        name="model_benchmark",
        version="0.1.0",
        description="对注册模型跑固定 prompt 集，测量延迟与 TPS",
        input_schema=ModelBenchmarkInput,
        output_schema=ModelBenchmarkOutput,
        execution_mode=ExecutionMode.ASYNC,
        default_model_profile="fast",
        allow_cloud=True,
        estimated_duration_ms=1_200_000,
        resource_level=ResourceLevel.MEDIUM,
        resource_class=ResourceClass.MODEL,
        supports_batch=True,
        provider="builtin",
    )

    async def _collect_items(
        self, payload: ModelBenchmarkInput
    ) -> list[tuple[str, dict[str, Any]]]:
        # 目标模型支持角色锚点与 registry key；留空时测 fast/general/reasoning 三个锚点
        explicit = payload.target_models
        targets = explicit or ["fast", "general", "reasoning"]
        resolved: dict[str, Any] = {}
        for target in targets:
            try:
                model = await self.deps.model_gateway.resolve(target)
            except ModelNotConfigured:
                if explicit:
                    raise
                continue  # 默认锚点未配置则跳过，至少跑已配置的角色
            resolved.setdefault(model.key, model)
        if not resolved:
            raise ModelNotConfigured("fast/general/reasoning", "三个默认锚点均未配置模型")

        items: list[tuple[str, dict[str, Any]]] = []
        prompts = PROMPT_SETS.get(payload.prompt_set, PROMPT_SETS["standard"])
        for model in resolved.values():
            for prompt in prompts:
                for i in range(payload.iterations):
                    key = f"{model.key}:{payload.prompt_set}:{i}"
                    items.append(
                        (
                            key,
                            {
                                "model_key": model.key,
                                "provider_key": model.provider_key,
                                "profile": model.role or "",
                                "prompt": prompt,
                                "prompt_set": payload.prompt_set,
                                "iteration": i,
                                "timeout_s": payload.timeout_s,
                            },
                        )
                    )
        return items

    async def _handle_item(
        self, key: str, payload: dict[str, Any], deps: Any
    ) -> dict[str, Any]:
        model_key = payload["model_key"]
        prompt = payload["prompt"]
        timeout_s = float(payload["timeout_s"])

        messages = [Message(role="user", content=prompt)]
        start = time.monotonic()
        # 基准测试属于模型检测，不是真实业务调用：标记为 probe，不写入调用日志。
        probe_ctx = CallContext(
            call_id=uuid.uuid4().hex,
            source=CallSource.PROBE,
            priority=Priority.SYSTEM,
        )
        try:
            with use_call_context(probe_ctx):
                output = await deps.model_gateway.complete(
                    model_key, messages, timeout_s=timeout_s
                )
        except Exception as exc:
            return {
                "model_key": model_key,
                "status": "error",
                "error_type": type(exc).__name__,
                "latency_ms": int((time.monotonic() - start) * 1000),
            }

        duration_ms = int((time.monotonic() - start) * 1000)
        tps = (
            output.completion_tokens / (duration_ms / 1000)
            if duration_ms > 0 and output.completion_tokens > 0
            else 0.0
        )
        return {
            "model_key": model_key,
            "status": "ok",
            "latency_ms": duration_ms,
            "prompt_tokens": output.prompt_tokens,
            "completion_tokens": output.completion_tokens,
            "tps": round(tps, 2),
        }

    def _build_output(self, summary: Any) -> BaseModel:
        # benchmark 返回聚合结果，用 BatchAgent 的基础输出即可
        return super()._build_output(summary)


SPEC = ModelBenchmarkAgent.spec
create_agent = ModelBenchmarkAgent


# P8：子包对外清单（registry 读取模块级 MANIFEST）
MANIFEST = SPEC
