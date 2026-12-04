"""批处理 Agent 基类辅助（P8 SDK 版）。

所有基于 BatchRunner 的 Agent 共享的 boilerplate：plan 默认一步 + run 组装 BatchRunner。
"""

from __future__ import annotations

from abc import ABC
from collections.abc import Awaitable, Callable
from typing import Any

from pydantic import BaseModel

from app.domain.agents._sdk.base import (
    AgentDeps,
    BaseAgent,
    Plan,
    ResourceClass,
    RunContext,
    StepPlan,
)
from app.domain.agents._sdk.batch import BatchConfig, BatchRunner


class BatchAgent(BaseAgent, ABC):
    """批处理 Agent 辅助基类。

    子类只需实现：
        - _collect_items(payload) -> list[tuple[str, dict]]  # 收集条目
        - _handle_item(key, payload, deps) -> dict            # 单条处理
    """

    resource_class = ResourceClass.MODEL  # 子类可覆盖
    supports_batch = True

    def __init__(self, deps: AgentDeps) -> None:
        super().__init__(deps)
        self._batch_store = None
        self._artifact_store = None
        # 延迟导入 store（避免循环）
        try:
            from app.infra.stores.batch_store import BatchStore
            self._batch_store = BatchStore()
        except Exception:
            pass
        try:
            from app.infra.stores.artifact_store import FileArtifactStore
            self._artifact_store = FileArtifactStore()
        except Exception:
            pass

    async def plan(self, payload: BaseModel) -> Plan:
        return Plan(steps=[StepPlan(name="batch_run", description="逐项处理")])

    async def run(self, payload: BaseModel, ctx: RunContext) -> BaseModel:
        items = await self._collect_items(payload)
        cfg = BatchConfig()
        runner = BatchRunner(
            batch_store=self._batch_store,
            artifact_store=self._artifact_store,
            deps=self.deps,
            ctx=ctx,
            cfg=cfg,
        )
        handle_fn: Callable[[str, dict[str, Any], Any], Awaitable[dict[str, Any]]] = (
            self._handle_item
        )
        summary = await runner.run_map(items=items, handle=handle_fn)
        return self._build_output(summary)

    # 子类必须实现
    async def _collect_items(self, payload: BaseModel) -> list[tuple[str, dict[str, Any]]]:
        raise NotImplementedError

    async def _handle_item(
        self, key: str, payload: dict[str, Any], deps: Any
    ) -> dict[str, Any]:
        raise NotImplementedError

    # 默认输出：子类可覆盖
    def _build_output(self, summary: Any) -> BaseModel:
        from pydantic import BaseModel as BM

        class BatchResult(BM):
            total: int = summary.total
            done: int = summary.done
            failed: int = summary.failed
            skipped: int = summary.skipped
            duration_ms: int = summary.duration_ms
            partial: bool = summary.partial
            output_artifact_id: str = summary.output_artifact_id
            report_artifact_id: str = summary.report_artifact_id

        return BatchResult()
