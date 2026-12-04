"""系统探针与健康检查（契约见 docs/04-接口/API.md §8）。"""

from __future__ import annotations

import asyncio
import logging
import time

import httpx
import psutil
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from app import __version__
from app.api.deps import require_user
from app.config import get_config
from app.db.session import check_database

logger = logging.getLogger(__name__)

router = APIRouter()

_started_at: float = time.monotonic()


def mark_started() -> None:
    """由应用 lifespan 调用，记录进程启动时刻。"""
    global _started_at
    _started_at = time.monotonic()


async def _probe(url: str) -> str:
    """探测外部服务：HTTP 状态 <500 视为 ok。"""
    try:
        async with httpx.AsyncClient(timeout=get_config().ready_probe_timeout_s) as client:
            response = await client.get(url)
        return "ok" if response.status_code < 500 else "error"
    except Exception:
        return "error"


async def _collect_dependencies() -> dict[str, str]:
    """并行探测外部 Ollama（对话/向量）、外部 SearXNG 与本地 SQLite。"""
    cfg = get_config()
    ollama, ollama_embed, searxng, sqlite_ok = await asyncio.gather(
        _probe(f"{cfg.ollama_base_url}/api/tags"),
        _probe(f"{cfg.ollama_embed_base_url}/api/tags"),
        _probe(f"{cfg.searxng_base_url}/healthz"),
        check_database(),
    )
    return {
        "ollama": ollama,
        "ollama_embed": ollama_embed,
        "sqlite": "ok" if sqlite_ok else "error",
        "searxng": searxng,
    }


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    """存活探针：进程活着即返回 200。"""
    return {"status": "ok"}


@router.get("/readyz")
async def readyz() -> JSONResponse:
    """就绪探针：依赖连通 + 内存水位。"""
    cfg = get_config()
    dependencies = await _collect_dependencies()
    mem_available_mb = psutil.virtual_memory().available // (1024 * 1024)

    reasons = [f"{name}_unavailable" for name, state in dependencies.items() if state != "ok"]
    if mem_available_mb < cfg.mem_min_available_mb:
        reasons.append("mem_available_low")

    body: dict[str, object] = {
        "status": "ready" if not reasons else "not_ready",
        "dependencies": dependencies,
        "mem_available_mb": mem_available_mb,
    }
    if reasons:
        body["reasons"] = reasons
        logger.warning("readyz_not_ready", extra={"event": "readyz_not_ready", "error_type": reasons[0]})
        return JSONResponse(body, status_code=503)
    return JSONResponse(body, status_code=200)


@router.get("/api/system/health")
async def system_health(_user: dict = Depends(require_user)) -> dict[str, object]:
    """详细健康信息：依赖状态 + 版本 + 运行时长（契约 04 §2.2：/api/* 需鉴权）。"""
    dependencies = await _collect_dependencies()
    overall = "ok" if all(state == "ok" for state in dependencies.values()) else "degraded"
    return {
        "status": overall,
        "version": __version__,
        "uptime_s": int(time.monotonic() - _started_at),
        "dependencies": dependencies,
    }
