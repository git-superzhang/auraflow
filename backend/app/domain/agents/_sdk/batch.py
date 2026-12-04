"""批处理内核（P8 SDK 版）。

所有「逐项处理」型 Agent 共用一个内核，Agent 只实现单条处理函数。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from app.db import repo
from app.db.base import utcnow_iso
from app.domain.config_errors import ConfigMissingError
from app.infra.providers.base import ModelNotConfigured

logger = logging.getLogger(__name__)


# 可重试错误类型（与 Worker._handle_failure 一致，扩展 queue_timeout）
RETRYABLE_BATCH = {"timeout", "network", "server_5xx", "rate_limited", "output_invalid", "queue_timeout"}


@dataclass
class BatchConfig:
    item_timeout_s: float = 120.0
    max_retries_per_item: int = 2
    progress_every: int = 5       # 每 N 条发一次进度
    progress_interval_s: float = 10.0  # 或每 N 秒（先到者）
    max_concurrent_items: int = 1     # batch 内部并发=1，由 Lane 保证


@dataclass
class BatchSummary:
    total: int = 0
    done: int = 0
    failed: int = 0
    skipped: int = 0
    duration_ms: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    error_list: list[str] = field(default_factory=list)
    partial: bool = False
    output_artifact_id: str = ""
    report_artifact_id: str = ""


class BatchRunner:
    """批处理执行器。

    用法：
        runner = BatchRunner(batch_store, artifact_store, deps, ctx, cfg)
        summary = await runner.run_map(
            items=[(key1, payload1), (key2, payload2), ...],
            handle=my_single_item_handler,
        )
    """

    def __init__(
        self,
        batch_store: Any,          # BatchStore 实例
        artifact_store: Any,       # ArtifactStore 实例（FileArtifactStore 或 None）
        deps: Any,                 # AgentDeps
        ctx: Any,                  # RunContext
        cfg: BatchConfig | None = None,
    ) -> None:
        self.batch_store = batch_store
        self.artifacts = artifact_store
        self.deps = deps
        self.ctx = ctx
        self.cfg = cfg or BatchConfig()

    async def run_map(
        self,
        items: list[tuple[str, dict[str, Any]]],
        handle: Callable[[str, dict[str, Any], Any], Awaitable[dict[str, Any]]],
    ) -> BatchSummary:
        """初始化台账 → 逐项（跳过已完成）→ 进度事件 → 汇总 → 产物。"""
        task_id = self.ctx.task_id
        run_id = self.ctx.run_id

        summary = BatchSummary(total=len(items))
        start_ts = time.monotonic()
        last_progress_ts = start_ts

        # 1. 初始化台账（首次运行）
        await self.batch_store.initialize_items(task_id, items)

        # 2. 取 pending 条目（续跑自动跳过已完成）
        pending_refs = await self.batch_store.list_pending(task_id, limit=len(items) + 1)
        pending_keys = {r.item_key for r in pending_refs}

        # 3. 逐条处理
        result_lines: list[dict[str, Any]] = []
        errors: list[str] = []
        done_count = 0
        failed_count = 0
        skipped_count = 0

        # 先把已完成/跳过的加进结果（续跑场景）
        for key, payload in items:
            if key not in pending_keys:
                result_lines.append({"item_key": key, "input": payload, "status": "skipped_existing"})
                skipped_count += 1

        for key, payload in items:
            if self.ctx.cancelled:
                logger.info("batch_cancelled", extra={"event": "batch_cancelled", "run_id": run_id})
                break
            # 让出：每条之间 asyncio.sleep(0) 保证 Lane 可以切换
            await asyncio.sleep(0)

            if key not in pending_keys:
                continue

            try:
                result = await asyncio.wait_for(
                    handle(key, payload, self.deps),
                    timeout=self.cfg.item_timeout_s,
                )
                output_json = json.dumps(result, ensure_ascii=False)
                await self.batch_store.mark_done(task_id, key, output_json)
                result_lines.append({"item_key": key, "input": payload, "output": result, "status": "done"})
                done_count += 1
            except asyncio.TimeoutError:
                await self._handle_item_failure(task_id, key, "timeout", 0, errors)
                failed_count += 1
            except (ConfigMissingError, ModelNotConfigured):
                # 配置缺失属于全局问题，不能降级成单条失败，必须让整个任务失败并提示
                raise
            except Exception as exc:
                error_type = type(exc).__name__.lower()
                if error_type in RETRYABLE_BATCH:
                    retry_count = 0
                    for attempt in range(1, self.cfg.max_retries_per_item + 1):
                        await asyncio.sleep(2 * attempt)
                        try:
                            result = await asyncio.wait_for(
                                handle(key, payload, self.deps),
                                timeout=self.cfg.item_timeout_s,
                            )
                            output_json = json.dumps(result, ensure_ascii=False)
                            await self.batch_store.mark_done(task_id, key, output_json)
                            result_lines.append({"item_key": key, "input": payload, "output": result, "status": "done"})
                            done_count += 1
                            break
                        except asyncio.TimeoutError:
                            retry_count += 1
                            continue
                        except (ConfigMissingError, ModelNotConfigured):
                            raise
                        except Exception:
                            retry_count += 1
                            continue
                    else:
                        # 重试耗尽
                        await self._handle_item_failure(task_id, key, error_type, retry_count, errors)
                        failed_count += 1
                else:
                    await self._handle_item_failure(task_id, key, error_type, 0, errors)
                    failed_count += 1

            # 4. 发进度事件
            now = time.monotonic()
            if (done_count + failed_count) % self.cfg.progress_every == 0 or (
                now - last_progress_ts >= self.cfg.progress_interval_s
            ):
                elapsed_ms = int((now - start_ts) * 1000)
                rate = done_count / max(elapsed_ms / 60000.0, 0.001)  # per minute
                total_items = done_count + failed_count + skipped_count
                eta_s = (summary.total - total_items) / max(rate / 60.0, 0.01)
                await self.ctx.emit(
                    "step_progress",
                    {
                        "run_id": run_id,
                        "done": done_count,
                        "failed": failed_count,
                        "skipped": skipped_count,
                        "total": summary.total,
                        "rate_per_min": round(rate, 1),
                        "eta_s": round(eta_s, 0),
                    },
                )
                # 任务进度落库（每 10 条）
                if (done_count + failed_count) % 10 == 0:
                    try:
                        progress_json = json.dumps(
                            {
                                "done": done_count,
                                "failed": failed_count,
                                "skipped": skipped_count,
                                "updated_at": utcnow_iso(),
                            },
                            ensure_ascii=False,
                        )
                        await repo.update_task(task_id, progress_json=progress_json)
                    except Exception:
                        pass
                last_progress_ts = now

        summary.done = done_count
        summary.failed = failed_count
        summary.skipped = skipped_count
        summary.duration_ms = int((time.monotonic() - start_ts) * 1000)
        summary.error_list = errors
        summary.partial = failed_count > 0 and done_count > 0

        # 5. 生成产物
        if self.artifacts and result_lines:
            output_text = json.dumps(result_lines, ensure_ascii=False, indent=2)
            output_ref = await self.artifacts.save(
                run_id,
                kind="batch_output",
                content=output_text,
                meta={"total": summary.total, "done": done_count, "failed": failed_count},
            )
            summary.output_artifact_id = output_ref.artifact_id

            # 报告 Markdown
            report_lines = [
                f"# 批处理报告",
                f"",
                f"- 总条目：{summary.total}",
                f"- 完成：{done_count}",
                f"- 失败：{failed_count}",
                f"- 跳过：{skipped_count}",
                f"- 耗时：{summary.duration_ms / 1000:.1f}s",
            ]
            if errors:
                report_lines.append("")
                report_lines.append("## 错误清单")
                for err in errors[:20]:
                    report_lines.append(f"- {err}")
            report_text = "\n".join(report_lines)
            report_ref = await self.artifacts.save(
                run_id,
                kind="batch_report",
                content=report_text,
                meta={"total": summary.total},
            )
            summary.report_artifact_id = report_ref.artifact_id

        return summary

    async def _handle_item_failure(
        self,
        task_id: str,
        item_key: str,
        error_type: str,
        retry_count: int,
        errors: list[str],
    ) -> None:
        await self.batch_store.mark_failed(
            task_id, item_key, error_type=error_type, retry_count=retry_count
        )
        errors.append(f"{item_key}: {error_type}")
