"""CallRecorder：记录每次模型调用到 DB + 全文文件（P7 §5.7）。

注意：本模块不在顶部导入 app.db.repo，而是在 record_call 内部延迟导入，
避免循环依赖（repo.py 会反向导入 CallRecord）。
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.infra.gateway.context import CallRecord, CallSource  # noqa: F401  # CallRecord 对外 re-export

logger = logging.getLogger(__name__)


# 延迟导入：repo → gateway.recorder → repo 会循环
# 所以不在模块顶部 import，而是在 record_call 内部 import repo.insert_model_call_log


# 这些 status 是队列/生命周期/中间态，不是真正的模型推理结果，
# 默认不写入 DB 调用日志，避免干扰统计和列表阅读。
_NON_BUSINESS_STATUS = frozenset({
    "cancelled",          # 排队中被取消 / 在途取消
    "breaker_open",       # Provider 熔断打开
    "queue_timeout",      # 等待超时
    "queue_overflow",     # 队列满
    "preempted",          # 被插队挤掉
    "skipped",            # 被跳过
})

# 检测/检活/基准测试等内部探查来源，不属于真实业务调用，一律不落库。
_NON_BUSINESS_SOURCES = frozenset({CallSource.PROBE})


class CallRecorder:
    """模型调用日志记录器。

    负责：
    1. 生成 call_id 并记录开始（queued）
    2. 记录结束（finished）并一次性写入 DB 摘要 + 全文文件
    3. 预留接口供 API 查询

    默认只记录真实推理结果（ok/error）。可通过 record_all=True 把队列/中间态
    也写入 DB（用于诊断）；probe 来源的内部探查调用始终不记录。
    """

    def __init__(
        self,
        *,
        detail_dir: Path | None = None,
        quota_mb: int = 512,
        record_all: bool = False,
    ) -> None:
        self.detail_dir = detail_dir or Path("data/model_calls")
        self.detail_dir.mkdir(parents=True, exist_ok=True)
        self.quota_mb = quota_mb
        self.record_all = record_all

    def generate_call_id(self) -> str:
        import uuid

        return uuid.uuid4().hex

    def _should_persist(self, record: CallRecord) -> bool:
        """决定这条记录是否应该写入 DB。

        默认规则：
          - ok / error（真实模型推理产生的结果）→ 写
          - cancelled / breaker_open / queue_timeout / queue_overflow / preempted / skipped
            等队列/状态类 → 不写（除非 record_all=True）
          - probe（检测/检活/基准测试等内部探查）→ 永不写
        """
        if record.source in _NON_BUSINESS_SOURCES:
            return False
        if self.record_all:
            return True
        if record.status in _NON_BUSINESS_STATUS:
            return False
        return True

    async def record_call(
        self,
        record: CallRecord,
        detail: dict[str, Any] | None = None,
    ) -> None:
        """一次性写入摘要 DB + 可选全文文件。"""
        # 过滤：队列/中间态/内部探查默认不持久化，只留 DEBUG 控制台痕迹
        if not self._should_persist(record):
            # 在途取消的模型日志默认不入库，但已产生的 Token/费用不能漏记。
            if (
                record.status == "cancelled"
                and record.api_key_id
                and record.source != CallSource.PUBLIC
                and (record.prompt_tokens or record.completion_tokens or record.cost_amount)
            ):
                try:
                    from app.services.quota import record_model_call_usage

                    await record_model_call_usage(record)
                except Exception as exc:  # noqa: BLE001
                    logger.error(
                        "api_usage_record_failed",
                        extra={"event": "api_usage_record_failed", "error_type": type(exc).__name__},
                        exc_info=exc,
                    )
            logger.debug(
                "model_call_skipped_non_business",
                extra={
                    "event": "model_call_skipped_non_business",
                    "status": record.status,
                    "op": record.op,
                    "registry_key": record.registry_key,
                    "provider_key": record.provider_key,
                    "call_id": record.call_id,
                },
            )
            return

        # 写全文文件
        if detail is not None:
            detail_ref = await self._write_detail(record.call_id, detail)
            record.detail_ref = detail_ref

        # 延迟导入 repo 避免循环依赖
        from app.db import repo

        try:
            await repo.insert_model_call_log(record)
        except Exception as exc:
            logger.error(
                "model_call_log_insert_failed",
                extra={"event": "model_call_log_insert_failed", "error_type": type(exc).__name__},
                exc_info=exc,
            )
            return

        # 后台 Agent 的用量在模型调用完成时入账，使多轮执行中的预算/TPM
        # 能及时看到消耗；公共 Chat/Router 仍由请求结束汇总，避免双计。
        if record.api_key_id and record.source != CallSource.PUBLIC:
            try:
                from app.services.quota import record_model_call_usage

                await record_model_call_usage(record)
            except Exception as exc:  # noqa: BLE001 - 用量失败不能中断模型主链
                logger.error(
                    "api_usage_record_failed",
                    extra={"event": "api_usage_record_failed", "error_type": type(exc).__name__},
                    exc_info=exc,
                )

    async def _write_detail(self, call_id: str, detail: dict[str, Any]) -> str:
        """写全文文件，返回相对 data/ 的路径。"""
        date_str = time.strftime("%Y%m%d")
        day_dir = self.detail_dir / date_str
        day_dir.mkdir(parents=True, exist_ok=True)
        path = day_dir / f"{call_id}.json"
        try:
            # 配额检查：当前日目录总大小
            total_mb = sum(f.stat().st_size for f in day_dir.glob("*.json")) / (1024 * 1024)
            if total_mb >= self.quota_mb:
                logger.warning(
                    "model_call_detail_quota_exceeded",
                    extra={
                        "event": "model_call_detail_quota_exceeded",
                        "call_id": call_id,
                        "quota_mb": self.quota_mb,
                    },
                )
                return f"{date_str}/{call_id}.json:truncated"

            path.write_text(json.dumps(detail, ensure_ascii=False, default=str), encoding="utf-8")
            return f"{date_str}/{call_id}.json"
        except Exception as exc:
            logger.error(
                "model_call_detail_write_failed",
                extra={"event": "model_call_detail_write_failed", "error_type": type(exc).__name__},
                exc_info=exc,
            )
            return ""

    # ---- 查询（供 API 调用） ----

    async def query(
        self,
        *,
        limit: int = 100,
        offset: int = 0,
        provider_key: str | None = None,
        registry_key: str | None = None,
        status: str | None = None,
        source: str | None = None,
        run_id: str | None = None,
        since: str | None = None,
    ) -> list[dict[str, Any]]:
        from app.db import repo

        return await repo.query_model_call_logs(
            limit=limit,
            offset=offset,
            provider_key=provider_key,
            registry_key=registry_key,
            status=status,
            source=source,
            run_id=run_id,
            since=since,
        )

    async def stats(self, *, since: str | None = None) -> dict[str, Any]:
        from app.db import repo

        return await repo.model_call_log_stats(since=since)

    def get_detail_path(self, ref: str) -> Path | None:
        if not ref or ref.endswith(":truncated"):
            return None
        return self.detail_dir / ref
