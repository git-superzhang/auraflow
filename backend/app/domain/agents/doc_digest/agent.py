"""doc_digest_agent：批量文档摘要（P7 §6.1）。

对知识库中的每个文档生成一页 Markdown 摘要。
"""

from __future__ import annotations

from app.domain.agents._sdk.base import AgentManifest
from app.domain.agents.doc_digest.config import CATEGORY, CONFIG_DEFAULTS, CONFIG_SCHEMA

from typing import Any

from pydantic import BaseModel, Field, PrivateAttr

from app.domain.agents._batch_agent_base import BatchAgent
from app.domain.agents.base import ExecutionMode, ResourceClass, ResourceLevel
from app.infra.model_types import Message


_DIGEST_SYSTEM = "你是文档摘要器。用中文生成简洁的一页 Markdown 摘要，包括：概述、要点（3-5 条）、关键数据。"


class DocDigestInput(BaseModel):
    target_docs: list[str] | None = Field(
        default=None, description="指定文档 ID 列表；None 表示全部 status=ready"
    )
    model: str | None = Field(
        default=None,
        description="模型（可选）：角色锚点 fast/general/reasoning/cloud 或 registry key；留空使用 general",
    )
    max_chars: int = Field(default=2000, description="单段输入最大字符数")
    prompt_id: str | None = Field(default=None, description="可选 Prompt 资产 ID")
    prompt_version: int | None = Field(default=None, ge=1, description="可选固定版本；留空使用最新版本")
    _prompt_template: str | None = PrivateAttr(default=None)


class DocDigestOutput(BaseModel):
    total: int = 0
    done: int = 0
    failed: int = 0
    skipped: int = 0
    duration_ms: int = 0
    partial: bool = False
    output_artifact_id: str = ""
    report_artifact_id: str = ""


class DocDigestAgent(BatchAgent):
    """文档批量摘要 Agent。"""

    spec = AgentManifest(
        category=CATEGORY,
        config_schema=CONFIG_SCHEMA,
        config_defaults=CONFIG_DEFAULTS,
        name="doc_digest",
        version="0.1.0",
        description="批量生成知识库文档的 Markdown 摘要",
        input_schema=DocDigestInput,
        output_schema=DocDigestOutput,
        execution_mode=ExecutionMode.BOTH,
        default_model_profile="general",
        allow_cloud=True,
        estimated_duration_ms=600_000,
        resource_level=ResourceLevel.MEDIUM,
        resource_class=ResourceClass.MODEL,
        supports_batch=True,
        roles_used=["general"],
        provider="builtin",
    )

    async def run(self, payload: BaseModel, ctx) -> BaseModel:
        """Override: 绑定 Prompt 版本后再执行批处理。"""
        assert isinstance(payload, DocDigestInput)
        await self._bind_prompt(payload, ctx)
        return await super().run(payload, ctx)

    async def _bind_prompt(self, payload: DocDigestInput, ctx) -> None:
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

    async def _collect_items(self, payload: DocDigestInput) -> list[tuple[str, dict[str, Any]]]:
        from app.db import repo

        if payload.target_docs:
            docs = []
            for did in payload.target_docs:
                doc = await repo.get_document(did)
                if doc:
                    docs.append(doc)
        else:
            from sqlalchemy import select
            from app.db.session import get_session_factory
            from app.db.models import Document

            async with get_session_factory()() as session:
                rows = (
                    await session.execute(
                        select(Document).where(Document.status.in_(["uploaded", "parsed"]))
                    )
                ).scalars()
                docs = list(rows)

        items: list[tuple[str, dict[str, Any]]] = []
        for doc in docs:
            items.append(
                (
                    doc.id,
                    {
                        "document_id": doc.id,
                        "filename": doc.filename,
                        "kind": doc.kind,
                        "target_model": payload.model,
                        "max_chars": payload.max_chars,
                        "prompt_template": payload._prompt_template,
                    },
                )
            )
        return items

    async def _handle_item(
        self, key: str, payload: dict[str, Any], deps: Any
    ) -> dict[str, Any]:
        from app.db import repo

        doc_id = payload["document_id"]
        max_chars = payload.get("max_chars", 2000)
        model = payload.get("target_model") or "general"

        # 获取前几个 chunk 作为输入
        from sqlalchemy import select
        from app.db.session import get_session_factory
        from app.db.models import Chunk

        async with get_session_factory()() as session:
            chunks = (
                await session.execute(
                    select(Chunk)
                    .where(Chunk.document_id == doc_id)
                    .order_by(Chunk.seq.asc())
                    .limit(20)
                )
            ).scalars()
            text = "\n".join(c.text for c in chunks)[:max_chars]

        if not text.strip():
            return {"document_id": doc_id, "summary": "", "status": "skipped_empty"}

        prompt_template = payload.get("prompt_template")
        system = (prompt_template or _DIGEST_SYSTEM).replace("{input}", text[:max_chars])
        messages = [
            Message(role="system", content=system),
            Message(role="user", content=f"请为以下文档生成一页 Markdown 摘要：\n\n{text}"),
        ]
        output = await deps.model_gateway.complete(model, messages, timeout_s=60)

        # 更新文档摘要
        await repo.update_document(doc_id, summary=output.text[:500])

        return {"document_id": doc_id, "summary": output.text}



SPEC = DocDigestAgent.spec
create_agent = DocDigestAgent


# P8：子包对外清单（registry 读取模块级 MANIFEST）
MANIFEST = SPEC
