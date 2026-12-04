"""知识库文档解析 Agent（docs/03-模块/知识库.md §3~§7）。

流程：提取文本 → 内容哈希去重 → 摘要/标签（失败降级 warning）→ 分块 →
Embedding → 落库，状态机 `uploaded → parsing → ready | failed`。
"""

from __future__ import annotations

from app.domain.agents._sdk.base import AgentManifest
from app.domain.agents.document.config import CATEGORY, CONFIG_DEFAULTS, CONFIG_SCHEMA

import hashlib
import logging
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, PrivateAttr

from app.config import get_config
from app.domain.agents.base import (
    AgentDeps,
    BaseAgent,
    ExecutionMode,
    Plan,
    ResourceLevel,
    RunContext,
    StepPlan,
)
from app.domain.pipeline.chunk import ChunkService
from app.infra.model_types import Message
from app.runtime_settings import get_runtime_settings

logger = logging.getLogger(__name__)

# profile_key 通过 models.properties 的角色锚点读取
FAST_PROFILE = get_config().get("anchor.fast", "minicpm-think")
SUMMARY_INPUT_CHARS = 6000
TAG_INPUT_CHARS = 3000


class DocumentInput(BaseModel):
    """文档解析任务入参。"""

    document_id: str
    file_path: str
    kind: Literal["markdown", "txt", "pdf"]
    filename: str = ""
    tags: list[str] = Field(default_factory=list)
    prompt_id: str | None = Field(default=None, description="可选 Prompt 资产 ID（用于摘要生成）")
    prompt_version: int | None = Field(default=None, ge=1, description="可选固定版本；留空使用最新版本")
    _prompt_template: str | None = PrivateAttr(default=None)


class DocumentOutput(BaseModel):
    """文档解析任务输出。"""

    document_id: str
    status: Literal["ready", "failed"]
    chunk_count: int = 0
    duplicate: bool = False
    error: str | None = None


class TagOutput(BaseModel):
    """minicpm-think 标签抽取结构。"""

    tags: list[str] = Field(default_factory=list, max_length=6)


SPEC = AgentManifest(
    category=CATEGORY,
    config_schema=CONFIG_SCHEMA,
    config_defaults=CONFIG_DEFAULTS,
    name="document",
    version="0.1.0",
    description="知识库文档解析：提取→摘要→标签→分块→Embedding",
    input_schema=DocumentInput,
    output_schema=DocumentOutput,
    execution_mode=ExecutionMode.ASYNC,
    default_model_profile=FAST_PROFILE,
    allow_cloud=True,
    estimated_duration_ms=60_000,
    resource_level=ResourceLevel.MEDIUM,
)

_SUMMARY_SYSTEM = "你是知识库文档摘要助手，输出不超过 120 字的中文摘要，不要客套与标题。"
_TAG_SYSTEM = """你是知识库标签抽取器，只输出 JSON：
{"tags": ["标签1", "标签2"]}
要求：2~6 个中文标签，覆盖主题与领域，不要输出解释。"""


class DocumentAgent(BaseAgent):
    """文档解析 Agent。"""

    spec = SPEC

    def __init__(self, deps: AgentDeps) -> None:
        super().__init__(deps)
        cfg = get_config()
        self.chunk_service = ChunkService(
            chunk_size=cfg.get_int("knowledge.chunk.size", 500),
            overlap=cfg.get_int("knowledge.chunk.overlap", 80),
        )
        self.embedding_model = get_runtime_settings().model.embedding.primary

    async def validate_input(self, payload: dict) -> BaseModel:
        return DocumentInput.model_validate(payload)

    async def plan(self, payload: BaseModel) -> Plan:
        return Plan(
            steps=[
                StepPlan(name="extract", description="按格式提取纯文本"),
                StepPlan(name="summarize", description="生成摘要与标签", retryable=False),
                StepPlan(name="chunk", description="分块"),
                StepPlan(name="embed", description="向量化"),
                StepPlan(name="save", description="落库"),
            ]
        )

    async def run(self, payload: BaseModel, ctx: RunContext) -> BaseModel:
        assert isinstance(payload, DocumentInput)
        await self._bind_prompt(payload, ctx)
        store = self.deps.document_store
        embedder = self.deps.embedding_service
        if store is None or embedder is None:
            raise RuntimeError("文档 Agent 缺少 document_store / embedding_service")

        # 幂等：进程重启后 recover 会重放未终态任务；已 ready 且有分块的文档直接跳过，
        # 避免重复解析（源文件可能已被清理）把 ready 打回 failed。
        existing_doc = await store.get_document(payload.document_id)
        if (
            existing_doc is not None
            and getattr(existing_doc, "status", None) == "ready"
            and (getattr(existing_doc, "chunk_count", 0) or 0) > 0
        ):
            await ctx.emit(
                "step_progress",
                {"run_id": ctx.run_id, "step_name": "save", "progress": 1.0, "skipped": "already_ready"},
            )
            return DocumentOutput(
                document_id=payload.document_id,
                status="ready",
                chunk_count=existing_doc.chunk_count,
            )

        await store.update_document(payload.document_id, status="parsing")
        embedded = False
        try:
            text = self._extract(payload.file_path, payload.kind)
            if not text.strip():
                raise ValueError("文档未提取到有效文本")
            digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
            await ctx.emit(
                "step_progress",
                {"run_id": ctx.run_id, "step_name": "extract", "progress": 1.0},
            )

            existing = await store.find_by_hash(digest)
            if existing is not None and existing.id != payload.document_id:
                # 内容去重：不重复分块/Embedding，直接复用已有结果
                await store.update_document(
                    payload.document_id,
                    status="ready",
                    summary="（重复文档）",
                    tags=payload.tags,
                    chunk_count=existing.chunk_count,
                )
                await ctx.emit(
                    "warning",
                    {"code": "duplicate_document", "message": "检测到重复文档，已复用已有分块"},
                )
                return DocumentOutput(
                    document_id=payload.document_id,
                    status="ready",
                    chunk_count=existing.chunk_count,
                    duplicate=True,
                )

            summary = await self._summarize(text, ctx, prompt_template=payload._prompt_template)
            auto_tags = await self._extract_tags(text, ctx)
            tags = sorted(set(payload.tags) | set(auto_tags))
            await ctx.emit(
                "step_progress",
                {"run_id": ctx.run_id, "step_name": "summarize", "progress": 1.0},
            )

            chunks = self.chunk_service.chunk(text)
            await ctx.emit(
                "step_progress",
                {"run_id": ctx.run_id, "step_name": "chunk", "progress": 1.0, "chunks": len(chunks)},
            )
            if not chunks:
                raise ValueError("文档分块结果为空")

            vectors = await embedder.embed(
                [chunk.text for chunk in chunks], model=self.embedding_model
            )
            embedded = True
            await store.replace_chunks(
                payload.document_id, chunks, vectors, self.embedding_model
            )
            await store.update_document(
                payload.document_id,
                status="ready",
                content_hash=digest,
                summary=summary,
                tags=tags,
                chunk_count=len(chunks),
            )
            await ctx.checkpoint("ready", {"chunks": len(chunks)})
            await ctx.emit(
                "step_progress",
                {"run_id": ctx.run_id, "step_name": "save", "progress": 1.0},
            )
            return DocumentOutput(
                document_id=payload.document_id,
                status="ready",
                chunk_count=len(chunks),
            )
        except Exception as exc:
            logger.warning(
                "document_parse_failed",
                extra={
                    "event": "document_parse_failed",
                    "error_type": type(exc).__name__,
                    "document_id": payload.document_id,
                },
            )
            await store.update_document(payload.document_id, status="failed")
            await ctx.emit(
                "warning",
                {"code": "parse_failed", "message": f"文档解析失败：{type(exc).__name__}"},
            )
            return DocumentOutput(
                document_id=payload.document_id,
                status="failed",
                error=f"{type(exc).__name__}: {exc}"[:300],
            )
        finally:
            if embedded:
                try:
                    await self.deps.model_gateway.unload(self.embedding_model)
                except Exception as exc:  # 卸载失败不影响解析结果
                    logger.warning(
                        "embedding_unload_failed",
                        extra={"event": "embedding_unload_failed", "error_type": type(exc).__name__},
                    )

    # ---- 解析 ----

    @staticmethod
    def _extract(file_path: str, kind: str) -> str:
        path = Path(file_path)
        if not path.is_file():
            raise FileNotFoundError(f"文件不存在: {file_path}")
        if kind in {"markdown", "txt"}:
            return path.read_text(encoding="utf-8", errors="replace")
        if kind == "pdf":
            from pypdf import PdfReader

            reader = PdfReader(str(path))
            pages = [page.extract_text() or "" for page in reader.pages]
            return "\n".join(pages)
        raise ValueError(f"不支持的文档类型: {kind}")

    # ---- Prompt 绑定 ----

    @staticmethod
    async def _bind_prompt(payload: DocumentInput, ctx: RunContext) -> None:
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

    # ---- 摘要 / 标签（失败降级，不阻塞 ready） ----

    async def _summarize(self, text: str, ctx: RunContext, prompt_template: str | None = None) -> str:
        system = (prompt_template or _SUMMARY_SYSTEM).replace("{input}", text[:SUMMARY_INPUT_CHARS])
        messages = [
            Message(role="system", content=system),
            Message(role="user", content=text[:SUMMARY_INPUT_CHARS]),
        ]
        try:
            output = await self.deps.model_gateway.complete(
                get_runtime_settings().model.fast.primary, messages
            )
            return output.text.strip()
        except Exception as exc:
            logger.warning(
                "document_summary_failed",
                extra={"event": "document_summary_failed", "error_type": type(exc).__name__},
            )
            await ctx.emit(
                "warning", {"code": "summary_failed", "message": "摘要生成失败，已跳过"}
            )
            return ""

    async def _extract_tags(self, text: str, ctx: RunContext) -> list[str]:
        messages = [
            Message(role="system", content=_TAG_SYSTEM),
            Message(role="user", content=text[:TAG_INPUT_CHARS]),
        ]
        try:
            output = await self.deps.model_gateway.complete_json(
                get_runtime_settings().model.fast.primary, messages, TagOutput
            )
            return [tag.strip() for tag in output.tags if tag.strip()][:6]
        except Exception as exc:
            logger.warning(
                "document_tags_failed",
                extra={"event": "document_tags_failed", "error_type": type(exc).__name__},
            )
            await ctx.emit(
                "warning", {"code": "tags_failed", "message": "标签抽取失败，仅使用用户标签"}
            )
            return []


def create_agent(deps: AgentDeps) -> BaseAgent:
    """工厂函数（注册表约定）。"""
    return DocumentAgent(deps)


# P8：子包对外清单（registry 读取模块级 MANIFEST）
MANIFEST = SPEC
