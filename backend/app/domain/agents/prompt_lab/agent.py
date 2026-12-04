"""prompt_lab_agent：Prompt 工程实验 Agent（P7 §7 prompt_lab）。

对比测试同一任务下多份 prompt template 的效果，自动选择最优。
"""

from __future__ import annotations

from app.domain.agents._sdk.base import AgentManifest
from app.domain.agents.prompt_lab.config import CATEGORY, CONFIG_DEFAULTS, CONFIG_SCHEMA

import time
from typing import Any

from pydantic import BaseModel, Field

from app.domain.agents._batch_agent_base import BatchAgent
from app.domain.agents.base import ExecutionMode, ResourceClass, ResourceLevel
from app.infra.model_types import Message
from app.infra.providers.base import ModelNotConfigured


class PromptLabInput(BaseModel):
    task: str = Field(description="任务描述（用于生成/选择 prompt）")
    model: str | None = Field(
        default=None,
        description="模型（可选）：角色锚点 fast/general/reasoning/cloud 或 registry key；留空使用 reasoning",
    )
    variants: list[str] | None = Field(default=None, description="候选 prompt 变体；None=自动生成 3 种")
    test_inputs: list[str] = Field(default_factory=list, description="测试输入集")
    iterations_per_variant: int = Field(default=1, ge=1, le=10)


class PromptLabOutput(BaseModel):
    best_prompt: str = ""
    scores: list[dict[str, Any]] = Field(default_factory=list)
    winner: str = ""


# 自动生成 prompt 变体的三个策略
_STRATEGIES = [
    ("concise", "简洁直答，只给最终答案"),
    ("step_by_step", "先列出思考步骤，再给出结论"),
    ("with_context", "假设自己是专家，用专业术语回答并引用参考"),
]


class PromptLabAgent(BatchAgent):
    spec = AgentManifest(
        category=CATEGORY,
        config_schema=CONFIG_SCHEMA,
        config_defaults=CONFIG_DEFAULTS,
        name="prompt_lab",
        version="0.1.0",
        description="对比多份 Prompt 变体在同一任务上的效果",
        input_schema=PromptLabInput,
        output_schema=PromptLabOutput,
        execution_mode=ExecutionMode.ASYNC,
        default_model_profile="reasoning",
        allow_cloud=True,
        estimated_duration_ms=600_000,
        resource_level=ResourceLevel.MEDIUM,
        resource_class=ResourceClass.MODEL,
        supports_batch=True,
        provider="builtin",
    )

    async def _collect_items(
        self, payload: PromptLabInput
    ) -> list[tuple[str, dict[str, Any]]]:
        # 确定 prompt 变体
        if payload.variants:
            prompt_variants = [(f"v{i}", v) for i, v in enumerate(payload.variants)]
        else:
            prompt_variants = [
                (name, f"你是{desc}。任务：{payload.task}\n\n问题：{{input}}")
                for name, desc in _STRATEGIES
            ]

        # 测试输入
        test_inputs = payload.test_inputs or [
            f"请{payload.task}的一个典型例子",
        ]

        items: list[tuple[str, dict[str, Any]]] = []
        for vname, template in prompt_variants:
            for inp in test_inputs:
                for it in range(payload.iterations_per_variant):
                    key = f"{vname}:{hash(inp) % 100000}:{it}"
                    items.append(
                        (
                            key,
                            {
                                "variant_name": vname,
                                "template": template,
                                "input": inp,
                                "target_model": payload.model,
                            },
                        )
                    )
        return items

    async def _handle_item(
        self, key: str, payload: dict[str, Any], deps: Any
    ) -> dict[str, Any]:
        template: str = payload["template"]
        inp: str = payload["input"]
        model: str = payload.get("target_model") or "reasoning"
        vname: str = payload["variant_name"]

        prompt_text = template.format(input=inp) if "{input}" in template else f"{prompt_text}\n\n{inp}"

        messages = [Message(role="user", content=prompt_text)]
        start = time.monotonic()
        try:
            output = await deps.model_gateway.complete(model, messages, timeout_s=120)
            duration_ms = int((time.monotonic() - start) * 1000)
            return {
                "variant": vname,
                "input": inp[:100],
                "status": "ok",
                "output_length": len(output.text),
                "completion_tokens": output.completion_tokens,
                "duration_ms": duration_ms,
                "tps": round(
                    output.completion_tokens / (duration_ms / 1000), 2
                ) if duration_ms > 0 else 0.0,
            }
        except ModelNotConfigured:
            raise
        except Exception as exc:
            return {
                "variant": vname,
                "input": inp[:100],
                "status": "error",
                "error_type": type(exc).__name__,
            }

    def _build_output(self, summary: Any) -> BaseModel:
        return super()._build_output(summary)


SPEC = PromptLabAgent.spec
create_agent = PromptLabAgent


# P8：子包对外清单（registry 读取模块级 MANIFEST）
MANIFEST = SPEC
