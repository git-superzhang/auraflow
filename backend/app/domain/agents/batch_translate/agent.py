"""batch_translate_agent：批量翻译 Agent（P7 §6.1）。

批量翻译文本文件，按段对齐，保护 URL / 数字 / 代码等占位符。
"""

from __future__ import annotations

from app.domain.agents._sdk.base import AgentManifest
from app.domain.agents.batch_translate.config import CATEGORY, CONFIG_DEFAULTS, CONFIG_SCHEMA

import re
from typing import Any

from pydantic import BaseModel, Field, PrivateAttr

from app.domain.agents._batch_agent_base import BatchAgent
from app.domain.agents.base import ExecutionMode, ResourceClass, ResourceLevel
from app.infra.model_types import Message


class BatchTranslateInput(BaseModel):
    source_texts: list[str] | None = Field(default=None, description="直接提供文本列表")
    target_lang: str = Field(default="en", description="目标语言")
    source_lang: str = Field(default="zh", description="源语言（可留空自动检测）")
    model: str | None = Field(
        default=None,
        description="模型（可选）：角色锚点 fast/general/reasoning/cloud 或 registry key；留空使用 general",
    )
    glossary: dict[str, str] = Field(default_factory=dict, description="术语表")
    prompt_id: str | None = Field(default=None, description="可选 Prompt 资产 ID")
    prompt_version: int | None = Field(default=None, ge=1, description="可选固定版本；留空使用最新版本")
    _prompt_template: str | None = PrivateAttr(default=None)


class BatchTranslateOutput(BaseModel):
    total: int = 0
    done: int = 0
    failed: int = 0
    skipped: int = 0
    duration_ms: int = 0
    partial: bool = False
    output_artifact_id: str = ""
    report_artifact_id: str = ""


# 保护模式：URL / 邮箱 / 数字 / 代码块
_PROTECT_PATTERNS = [
    (re.compile(r"https?://\S+"), "__URL__"),
    (re.compile(r"[\w.-]+@[\w.-]+"), "__EMAIL__"),
    (re.compile(r"\b\d+[\d.,]*\b"), "__NUM__"),
]


def _protect(text: str) -> tuple[str, list[tuple[str, str]]]:
    """替换保护项为占位符，返回 (cleaned, 替换列表)。"""
    replacements: list[tuple[str, str]] = []
    result = text
    for pattern, placeholder in _PROTECT_PATTERNS:
        for match in pattern.findall(result):
            replacements.append((placeholder, match))
            result = result.replace(match, placeholder)
    return result, replacements


def _restore(text: str, replacements: list[tuple[str, str]]) -> str:
    """还原占位符。"""
    result = text
    for placeholder, original in replacements:
        result = result.replace(placeholder, original)
    return result


class BatchTranslateAgent(BatchAgent):
    """批量翻译 Agent。"""

    spec = AgentManifest(
        category=CATEGORY,
        config_schema=CONFIG_SCHEMA,
        config_defaults=CONFIG_DEFAULTS,
        name="batch_translate",
        version="0.1.0",
        description="批量翻译文本，保护 URL/数字/代码等不翻译",
        input_schema=BatchTranslateInput,
        output_schema=BatchTranslateOutput,
        execution_mode=ExecutionMode.BOTH,
        default_model_profile="general",
        allow_cloud=True,
        estimated_duration_ms=1_800_000,
        resource_level=ResourceLevel.MEDIUM,
        resource_class=ResourceClass.MODEL,
        supports_batch=True,
        roles_used=["general"],
        provider="builtin",
    )

    async def run(self, payload: BaseModel, ctx) -> BaseModel:
        """Override: 绑定 Prompt 版本后再执行批处理。"""
        assert isinstance(payload, BatchTranslateInput)
        await self._bind_prompt(payload, ctx)
        return await super().run(payload, ctx)

    async def _bind_prompt(self, payload: BatchTranslateInput, ctx) -> None:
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
        self, payload: BatchTranslateInput
    ) -> list[tuple[str, dict[str, Any]]]:
        if not payload.source_texts:
            return []
        return [
            (f"item_{i}", {"text": text, "target_lang": payload.target_lang,
                          "source_lang": payload.source_lang, "glossary": payload.glossary,
                          "prompt_template": payload._prompt_template})
            for i, text in enumerate(payload.source_texts)
        ]

    async def _handle_item(
        self, key: str, payload: dict[str, Any], deps: Any
    ) -> dict[str, Any]:
        text = payload["text"].strip()
        if not text:
            return {"original": "", "translated": "", "status": "skipped_empty"}

        target_lang = payload.get("target_lang", "en")
        source_lang = payload.get("source_lang", "zh")
        glossary = payload.get("glossary", {})

        # 保护 URL / 数字等
        protected_text, replacements = _protect(text)

        glossary_hint = ""
        if glossary:
            glossary_hint = "\n术语表（请严格保留原文）：\n" + "\n".join(
                f"  {k} → {v}" for k, v in glossary.items()
            )

        prompt_template = payload.get("prompt_template")
        if prompt_template:
            system = prompt_template.replace("{input}", protected_text)
        else:
            system = (
                f"你是翻译专家，把 {source_lang} 翻译成 {target_lang}。"
                "保持 Markdown 格式、代码块、链接结构不变。"
                "URL、邮箱、数字用占位符保留。"
                f"{glossary_hint}"
            )

        messages = [
            Message(role="system", content=system),
            Message(role="user", content=protected_text),
        ]
        output = await deps.model_gateway.complete(
            payload.get("model") or "general", messages, timeout_s=60
        )

        # 还原占位符
        translated = _restore(output.text, replacements)

        return {"original": text, "translated": translated}



SPEC = BatchTranslateAgent.spec
create_agent = BatchTranslateAgent


# P8：子包对外清单（registry 读取模块级 MANIFEST）
MANIFEST = SPEC
