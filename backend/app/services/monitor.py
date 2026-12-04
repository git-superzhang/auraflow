"""monitor API：系统监控 + 阈值告警（P7 §9）。

暴露 /api/monitor/overview、/api/monitor/alerts、/api/monitor/running 等端点。
8 条阈值规则由 MonitorService 执行。
"""

from __future__ import annotations

import logging
import shutil
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import sqlalchemy as sa

from app.config import BACKEND_ROOT, get_config
from app.db.base import utcnow_iso
from app.db.session import get_session_factory

logger = logging.getLogger(__name__)
_VECTOR_WRITE_FAILURES: deque[float] = deque()
_VECTOR_FAILURE_LOCK = threading.Lock()
_VECTOR_FAILURE_WINDOW_S = 3600.0


class _VectorFailureCollector(logging.Handler):
    """收集本进程真实 vector_writeback_failed 事件，供 overview 计算告警。"""

    def emit(self, record: logging.LogRecord) -> None:
        if getattr(record, "event", None) != "vector_writeback_failed":
            return
        now = time.monotonic()
        with _VECTOR_FAILURE_LOCK:
            _VECTOR_WRITE_FAILURES.append(now)
            self._prune_locked(now)

    @staticmethod
    def _prune_locked(now: float) -> None:
        cutoff = now - _VECTOR_FAILURE_WINDOW_S
        while _VECTOR_WRITE_FAILURES and _VECTOR_WRITE_FAILURES[0] < cutoff:
            _VECTOR_WRITE_FAILURES.popleft()


def _vector_write_failure_count() -> int:
    now = time.monotonic()
    with _VECTOR_FAILURE_LOCK:
        _VectorFailureCollector._prune_locked(now)
        return len(_VECTOR_WRITE_FAILURES)


def _reset_vector_write_failures() -> None:
    """仅供测试隔离使用。"""
    with _VECTOR_FAILURE_LOCK:
        _VECTOR_WRITE_FAILURES.clear()


_vector_failure_collector = _VectorFailureCollector(level=logging.WARNING)
logging.getLogger("app.infra.vector_layer").addHandler(_vector_failure_collector)


@dataclass
class Alert:
    level: str        # info / warning / error
    code: str         # 告警码
    message: str
    detail: str = ""
    ts: float = field(default_factory=time.monotonic)


# P7 §9 八条阈值告警规则
def _lane_counts(lane: Any) -> tuple[int, int, bool]:
    """兼容 LaneSnapshot 与测试桩，统一取在途/等待数和实时等待标志。"""
    waiting = getattr(lane, "waiting", 0)
    in_flight = getattr(lane, "in_flight", 0)
    waiting_count = len(waiting) if isinstance(waiting, (list, tuple)) else int(waiting or 0)
    in_flight_count = len(in_flight) if isinstance(in_flight, (list, tuple)) else int(in_flight or 0)
    interactive = getattr(lane, "interactive_pending", None)
    if interactive is None:
        interactive = bool(getattr(lane, "has_realtime_waiting", False))
    return in_flight_count, waiting_count, bool(interactive)


def evaluate_alerts(
    lanes: list[Any],
    tasks_running: int,
    stats: dict[str, Any],
    *,
    stale_leases: int = 0,
    backup_age_hours: float | None = None,
    backup_max_age_hours: float = 48.0,
    disk: dict[str, Any] | None = None,
    database: dict[str, Any] | None = None,
    disk_min_free_percent: float = 10.0,
    wal_max_bytes: int = 64 * 1024 * 1024,
    db_max_bytes: int = 0,
    vector_write_failures: int = 0,
    vector_write_failure_threshold: int = 1,
) -> list[Alert]:
    alerts: list[Alert] = []

    # 1. Provider 熔断
    for lane in lanes:
        state = getattr(lane.breaker_state, "value", lane.breaker_state)
        if state == "open":
            alerts.append(Alert("error", "lane_breaker_open", f"Lane {lane.key} 熔断中", "连续 5 次失败或窗口失败率 ≥ 80%"))
        elif state == "half_open":
            alerts.append(Alert("warning", "lane_breaker_half_open", f"Lane {lane.key} 半开探测中", "即将恢复"))

    # 2. Lane 排队积压
    for lane in lanes:
        _, waiting_count, _ = _lane_counts(lane)
        if waiting_count >= 50:
            alerts.append(Alert("warning", "lane_queue_backlog", f"Lane {lane.key} 排队积压 {waiting_count}", f"预计等待 {round(lane.estimated_wait_s)}s"))

    # 3. 交互请求被阻塞
    for lane in lanes:
        _, waiting_count, interactive_pending = _lane_counts(lane)
        if interactive_pending and waiting_count > 0:
            alerts.append(Alert("info", "interactive_blocked", f"Lane {lane.key} 有交互请求被批处理阻塞"))

    # 4. Lane 暂停
    for lane in lanes:
        if lane.paused:
            alerts.append(Alert("warning", "lane_paused", f"Lane {lane.key} 已暂停", lane.paused_reason or ""))

    # 5. 模型调用失败率 > 10%
    total = stats.get("total", 0)
    error = stats.get("error", 0)
    if total >= 20 and error / total > 0.1:
        alerts.append(Alert("error", "high_error_rate", f"最近窗口失败率 {error / total * 100:.1f}%", f"{error}/{total} 失败"))

    # 6. 平均排队等待 > 30s
    avg_queue = stats.get("avg_queue_wait_ms", 0) or 0
    if avg_queue > 30000:
        alerts.append(Alert("warning", "high_queue_wait", f"平均排队等待 {avg_queue / 1000:.1f}s", "目标 < 10s"))

    # 7. 无运行中任务但 Agent 数量多（资源未利用？）—— info 级
    if tasks_running == 0 and len(lanes) > 0:
        alerts.append(Alert("info", "idle_system", "系统空闲", "无任务运行"))

    # 8. P2：过期租约 / 备份年龄
    if stale_leases > 0:
        alerts.append(
            Alert(
                "error",
                "stale_lease",
                f"有 {stale_leases} 个任务租约已过期",
                "到期扫描器将尝试接管或标记失败",
            )
        )
    if backup_age_hours is None:
        alerts.append(
            Alert("info", "backup_missing", "未发现可用备份", "请配置定时备份")
        )
    elif backup_age_hours > backup_max_age_hours:
        alerts.append(
            Alert(
                "warning",
                "backup_stale",
                f"最近备份已 {backup_age_hours:.1f} 小时",
                f"目标 < {backup_max_age_hours:.0f} 小时",
            )
        )

    if disk and disk.get("total_bytes", 0) > 0:
        free_percent = float(disk.get("free_percent", 0.0))
        if free_percent < disk_min_free_percent:
            alerts.append(
                Alert(
                    "warning",
                    "disk_space_low",
                    f"数据目录可用磁盘仅 {free_percent:.1f}%",
                    f"阈值 {disk_min_free_percent:.1f}%，路径 {disk.get('path', '')}",
                )
            )

    if database:
        wal_bytes = int(database.get("wal_bytes", 0) or 0)
        if wal_max_bytes > 0 and wal_bytes > wal_max_bytes:
            alerts.append(
                Alert(
                    "warning",
                    "sqlite_wal_large",
                    f"SQLite WAL 已 {wal_bytes / 1024 / 1024:.1f} MiB",
                    f"阈值 {wal_max_bytes / 1024 / 1024:.1f} MiB；检查长事务与备份",
                )
            )
        db_bytes = int(database.get("db_bytes", 0) or 0)
        if db_max_bytes > 0 and db_bytes > db_max_bytes:
            alerts.append(
                Alert(
                    "warning",
                    "sqlite_db_large",
                    f"SQLite 主库已 {db_bytes / 1024 / 1024:.1f} MiB",
                    f"阈值 {db_max_bytes / 1024 / 1024:.1f} MiB；检查日志与数据保留",
                )
            )

    if (
        vector_write_failures >= vector_write_failure_threshold
        and vector_write_failure_threshold > 0
    ):
        alerts.append(
            Alert(
                "warning",
                "vector_writeback_failed",
                f"最近 1 小时向量写入/回写失败 {vector_write_failures} 次",
                "检查向量 JSON 写权限、磁盘空间和 embedding 维度；仅统计本进程事件",
            )
        )

    return alerts


def _resolve_backend_path(raw: str | Path) -> Path:
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = BACKEND_ROOT / path
    return path.resolve()


def _sqlite_db_path(database_url: str | None = None) -> Path | None:
    """从同步/异步 SQLite URL 得到真实主库路径；非 SQLite 返回 None。"""
    url = database_url or get_config().database_url
    for prefix in ("sqlite+aiosqlite:///", "sqlite:///"):
        if url.startswith(prefix):
            raw = url[len(prefix) :].split("?", 1)[0]
            if not raw or raw == ":memory:":
                return None
            return _resolve_backend_path(raw)
    return None


def _storage_snapshot(
    db_path: Path | None = None, *, disk_path: Path | None = None
) -> tuple[dict[str, Any], dict[str, Any]]:
    """采集真实文件大小与 shutil.disk_usage，不使用估算或固定指标。"""
    path = db_path or _sqlite_db_path()
    target = disk_path or (path.parent if path is not None else BACKEND_ROOT / "data")
    target = _resolve_backend_path(target)
    while not target.exists() and target.parent != target:
        target = target.parent
    usage = shutil.disk_usage(target)
    disk = {
        "path": str(target),
        "total_bytes": usage.total,
        "used_bytes": usage.used,
        "free_bytes": usage.free,
        "free_percent": (usage.free / usage.total * 100.0) if usage.total else 0.0,
    }
    database = {
        "path": str(path) if path is not None else None,
        "db_bytes": path.stat().st_size if path is not None and path.is_file() else 0,
        "wal_path": f"{path}-wal" if path is not None else None,
        "wal_bytes": (
            Path(f"{path}-wal").stat().st_size
            if path is not None and Path(f"{path}-wal").is_file()
            else 0
        ),
    }
    return disk, database


def _latest_backup_age_hours(
    backup_dir: Path | None = None, *, now: float | None = None
) -> float | None:
    """扫描备份目录，返回最近一次数据库/manifest 文件的年龄（小时）。"""
    if backup_dir is None:
        cfg = get_config()
        backup_dir = _resolve_backend_path(
            cfg.get("backup.dir", "data/backups") or "data/backups"
        )
    if not backup_dir.is_dir():
        return None
    files = list(backup_dir.rglob("*.db")) + list(backup_dir.rglob("manifest.json"))
    if not files:
        return None
    newest = max(path.stat().st_mtime for path in files)
    current = time.time() if now is None else now
    return max((current - newest) / 3600.0, 0.0)


async def fetch_monitor_overview(
    lanes,
    stats,
    *,
    limit_running_tasks: int = 10,
) -> dict[str, Any]:
    """汇总监控面板的 KPI + 告警 + 运行中任务。"""
    lane_list = list(lanes)

    # 拉取最近运行中任务；running 数量用于 idle 判定，queued 单独计数。
    running_tasks: list[dict[str, Any]] = []
    tasks_running = 0
    stale_leases = 0
    try:
        async with get_session_factory()() as session:
            tasks = (
                await session.execute(
                    sa.text(
                        "SELECT id, agent_id, status, tier, priority, started_at"
                        " FROM tasks WHERE status IN ('running', 'queued')"
                        " ORDER BY started_at DESC LIMIT :limit"
                    ),
                    {"limit": limit_running_tasks},
                )
            ).fetchall()
            count_row = await session.execute(
                sa.text("SELECT COUNT(*) FROM tasks WHERE status = 'running'")
            )
            tasks_running = int(count_row.scalar_one() or 0)
            stale_row = await session.execute(
                sa.text(
                    "SELECT COUNT(*) FROM tasks WHERE status = 'running'"
                    " AND lease_expires_at IS NOT NULL AND lease_expires_at < :now"
                ),
                {"now": utcnow_iso()},
            )
            stale_leases = int(stale_row.scalar_one() or 0)
            running_tasks = [
                {
                    "task_id": t[0],
                    "agent_id": t[1],
                    "status": t[2],
                    "tier": t[3],
                    "priority": t[4],
                    "started_at": t[5],
                }
                for t in tasks
            ]
    except Exception as exc:
        logger.warning("monitor_running_fetch_failed", exc_info=exc)

    cfg = get_config()
    disk, database = _storage_snapshot()
    alerts = evaluate_alerts(
        lane_list,
        tasks_running,
        stats,
        stale_leases=stale_leases,
        backup_age_hours=_latest_backup_age_hours(),
        backup_max_age_hours=cfg.get_float("backup.max_age_hours", 48.0),
        disk=disk,
        database=database,
        disk_min_free_percent=cfg.get_float("monitor.disk_min_free_percent", 10.0),
        wal_max_bytes=cfg.get_int("monitor.wal_max_bytes", 64 * 1024 * 1024),
        db_max_bytes=cfg.get_int("monitor.db_max_bytes", 0),
        vector_write_failures=_vector_write_failure_count(),
        vector_write_failure_threshold=cfg.get_int(
            "monitor.vector_write_failure_threshold", 1
        ),
    )

    return {
        "ts": utcnow_iso(),
        "lanes": [
            {
                "key": l.key,
                "in_flight": _lane_counts(l)[0],
                "waiting": _lane_counts(l)[1],
                "breaker_state": getattr(l.breaker_state, "value", l.breaker_state),
                "paused": l.paused,
            }
            for l in lane_list
        ],
        "stats": stats,
        "running_tasks": running_tasks,
        "storage": {"disk": disk, "database": database},
        "alerts": [
            {
                "level": a.level,
                "code": a.code,
                "message": a.message,
                "detail": a.detail,
            }
            for a in alerts
        ],
    }
