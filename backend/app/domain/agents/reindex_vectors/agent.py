"""reindex_vectors_agent：全量重新嵌入知识库 Chunks。

按批生成并持久化任务进度；最终在单个事务中更新全部 Chunk。
失败或重启后复用同一 Task 从头重试，不声称支持临时向量断点续跑。
"""

from __future__ import annotations

import time

from app.domain.agents._sdk.base import AgentManifest
from app.domain.agents.reindex_vectors.config import CATEGORY, CONFIG_DEFAULTS, CONFIG_SCHEMA

from typing import Any

from pydantic import BaseModel, Field

from app.domain.agents._batch_agent_base import BatchAgent
from app.domain.agents.base import ExecutionMode, ResourceClass, ResourceLevel
from app.services.knowledge import KnowledgeService


class ReindexVectorsInput(BaseModel):
    model: str | None = Field(
        default=None,
        description="Embedding 模型（可选）：角色锚点 embedding 或 registry key；留空使用 embedding 锚点",
    )
    scope: str = Field(default="all", description="all | model_mismatch")


class ReindexVectorsOutput(BaseModel):
    total: int = 0
    done: int = 0
    failed: int = 0
    skipped: int = 0
    duration_ms: int = 0
    partial: bool = False
    output_artifact_id: str = ""
    report_artifact_id: str = ""


class ReindexVectorsAgent(BatchAgent):
    """全量重新嵌入 Agent。"""

    spec = AgentManifest(
        category=CATEGORY,
        config_schema=CONFIG_SCHEMA,
        config_defaults=CONFIG_DEFAULTS,
        name="reindex_vectors",
        version="0.1.0",
        description="全量重新嵌入知识库 Chunks（模型变更后重跑）",
        input_schema=ReindexVectorsInput,
        output_schema=ReindexVectorsOutput,
        execution_mode=ExecutionMode.BOTH,
        default_model_profile="embedding",
        allow_cloud=False,
        estimated_duration_ms=3_600_000,
        resource_level=ResourceLevel.HIGH,
        resource_class=ResourceClass.MODEL,
        supports_batch=True,
        roles_used=["embedding"],
        provider="builtin",
    )

    async def run(self, payload: BaseModel, ctx: Any) -> ReindexVectorsOutput:
        """分批生成、持久化进度，最终单事务切换；恢复时从头全量重试。"""
        assert isinstance(payload, ReindexVectorsInput)
        started = time.perf_counter()
        target = payload.model or "embedding"
        resolved_key = target
        if not payload.model:
            resolved = await self.deps.model_gateway.resolve("embedding")
            resolved_key = resolved.key
        # 开始即写恢复点：进程重启后 Worker 可重新排队；resume API 也可重建 Run。
        await ctx.checkpoint(
            "reembed_started",
            {
                "target_model": resolved_key,
                "resume_mode": "full_restart",
                "vector_checkpoint": False,
            },
        )

        async def emit_progress(progress: dict[str, Any]) -> None:
            total = max(1, int(progress.get("total") or 0))
            await ctx.emit(
                "step_progress",
                {
                    "run_id": ctx.run_id,
                    "step_name": str(progress.get("phase") or "generate"),
                    "progress": min(1.0, int(progress.get("processed") or 0) / total),
                    **progress,
                },
            )

        service = KnowledgeService(self.deps.embedding_service or self.deps.model_gateway)
        total = await service.rebuild_embeddings(
            resolved_key,
            task_id=ctx.task_id or None,
            progress_callback=emit_progress,
        )
        await ctx.checkpoint(
            "reembed_started",
            {
                "target_model": resolved_key,
                "resume_mode": "full_restart",
                "vector_checkpoint": False,
                "total": total,
                "committed": True,
            },
        )
        return ReindexVectorsOutput(
            total=total,
            done=total,
            duration_ms=int((time.perf_counter() - started) * 1000),
            partial=False,
        )

    async def _collect_items(
        self, payload: ReindexVectorsInput
    ) -> list[tuple[str, dict[str, Any]]]:
        """保留 BatchAgent 接口；实际 run 使用全量事务，不逐条提交。"""
        return []

    async def _handle_item(
        self, key: str, payload: dict[str, Any], deps: Any
    ) -> dict[str, Any]:
        raise NotImplementedError("reindex_vectors 使用 run() 的全量事务实现")



SPEC = ReindexVectorsAgent.spec
create_agent = ReindexVectorsAgent


# P8：子包对外清单（registry 读取模块级 MANIFEST）
MANIFEST = SPEC
