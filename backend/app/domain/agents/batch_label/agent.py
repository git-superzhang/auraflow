"""batch_label_agent：批量分类标注（P7 §6.1）。

给一批文本打标签，支持自定义标签集。
"""

from __future__ import annotations

from app.domain.agents._sdk.base import AgentManifest
from app.domain.agents.batch_label.config import CATEGORY, CONFIG_DEFAULTS, CONFIG_SCHEMA

import json
from typing import Any

from pydantic import BaseModel, Field, PrivateAttr

from app.domain.agents._batch_agent_base import BatchAgent
from app.domain.agents.base import ExecutionMode, ResourceClass, ResourceLevel
from app.infra.model_types import Message
from app.infra.providers.base import ModelNotConfigured


_LABEL_SYSTEM_TEMPLATE = (
    "你是文本分类器。根据输入文本的意图，从给定标签中选择最匹配的一个。"
    "标签集合：{labels}\n\n"
    '只输出 JSON，格式：{{"label": "<selected>"}}'
)


class BatchLabelInput(BaseModel):
    texts: list[str] | None = Field(default=None, description="待标注文本列表")
    labels: list[str] = Field(default=["chat", "translate", "rewrite", "summarize", "search"],
                              description="标签集合")
    model: str | None = Field(
        default=None,
        description="模型（可选）：角色锚点 fast/general/reasoning/cloud 或 registry key；留空使用 fast",
    )
    prompt_id: str | None = Field(default=None, description="可选 Prompt 资产 ID")
    prompt_version: int | None = Field(default=None, ge=1, description="可选固定版本；留空使用最新版本")
    _prompt_template: str | None = PrivateAttr(default=None)


class BatchLabelOutput(BaseModel):
    total: int = 0
    done: int = 0
    failed: int = 0
    skipped: int = 0
    duration_ms: int = 0
    partial: bool = False
    output_artifact_id: str = ""
    report_artifact_id: str = ""


class BatchLabelAgent(BatchAgent):
    """批量分类标注 Agent。"""

    spec = AgentManifest(
        category=CATEGORY,
        config_schema=CONFIG_SCHEMA,
        config_defaults=CONFIG_DEFAULTS,
        name="batch_label",
        version="0.1.0",
        description="批量给文本打分类标签",
        input_schema=BatchLabelInput,
        output_schema=BatchLabelOutput,
        execution_mode=ExecutionMode.BOTH,
        default_model_profile="fast",
        allow_cloud=True,
        estimated_duration_ms=300_000,
        resource_level=ResourceLevel.LOW,
        resource_class=ResourceClass.MODEL,
        supports_batch=True,
        roles_used=["fast"],
        provider="builtin",
    )

    async def run(self, payload: BaseModel, ctx) -> BaseModel:
        """Override: 绑定 Prompt 版本后再执行批处理。"""
        assert isinstance(payload, BatchLabelInput)
        await self._bind_prompt(payload, ctx)
        return await super().run(payload, ctx)

    async def _bind_prompt(self, payload: BatchLabelInput, ctx) -> None:
        """可选 Prompt 版本绑定。"""
        if not payload.prompt_id:
            return
        from app.db import repo
        from app.services.prompt_binding import resolve_prompt

        prompt_id, version, template = await resolve_prompt(
            payload.prompt_id, payload.prompt_version
        )
        payload.prompt_id = prompt_id
        payload.prompt_version = version
        payload._prompt_template = template
        if ctx.task_id:
            await repo.update_task(
                ctx.task_id, prompt_id=prompt_id, prompt_version=version
            )

    async def _collect_items(
        self, payload: BatchLabelInput
    ) -> list[tuple[str, dict[str, Any]]]:
        if not payload.texts:
            return []
        return [
            (f"item_{i}", {"text": text, "labels": payload.labels,
                          "prompt_template": payload._prompt_template})
            for i, text in enumerate(payload.texts)
        ]

    async def _handle_item(
        self, key: str, payload: dict[str, Any], deps: Any
    ) -> dict[str, Any]:
        text = payload["text"].strip()
        labels = payload["labels"]
        if not text:
            return {"text": "", "label": None, "status": "skipped_empty"}

        # 构造系统提示：有自定义 template 则使用
        prompt_template = payload.get("prompt_template")
        if prompt_template:
            system = prompt_template.replace("{input}", text[:2000]).replace("{labels}", str(labels))
        else:
            system = _LABEL_SYSTEM_TEMPLATE.replace("{labels}", str(labels))
        messages = [
            Message(role="system", content=system),
            Message(role="user", content=text[:2000]),
        ]
        try:
            output = await deps.model_gateway.complete(
                payload.get("model") or "fast", messages, json=True, timeout_s=30
            )
            # 尝试解析 JSON
            text = output.text.strip()
            if text.startswith("```"):
                text = text.split("```")[1].strip()
                if text.startswith("json"):
                    text = text[4:].strip()
            result = json.loads(text)
            label = result.get("label", "unknown")
        except ModelNotConfigured:
            raise
        except Exception:
            label = "parse_failed"

        return {"text": text[:200], "label": label}



SPEC = BatchLabelAgent.spec
create_agent = BatchLabelAgent


# P8：子包对外清单（registry 读取模块级 MANIFEST）
MANIFEST = SPEC
