"""并发网页抓取（docs/03-模块/搜索管线.md §5）。"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Iterable

import httpx
from pydantic import BaseModel

from app.config import get_config

logger = logging.getLogger(__name__)


class RawPage(BaseModel):
    """抓取结果（原始 HTML）。"""

    url: str
    html: str | None = None
    status: int = 0
    fetch_ms: int = 0
    error: str | None = None


class FetchService:
    """并发抓取：单页超时、单页字节上限，失败页不阻断整体管线。"""

    def __init__(
        self,
        *,
        client: httpx.AsyncClient | None = None,
        concurrency: int | None = None,
        timeout_s: float | None = None,
        max_bytes: int | None = None,
        user_agent: str | None = None,
    ) -> None:
        cfg = get_config()
        self.concurrency = concurrency or cfg.get_int("search.fetch_concurrency", 3)
        self.timeout_s = timeout_s if timeout_s is not None else cfg.get_float(
            "search.fetch_timeout_s", 10.0
        )
        self.max_bytes = max_bytes or cfg.get_int("search.fetch_max_bytes", 5 * 1024 * 1024)
        self.user_agent = user_agent or cfg.get(
            "search.fetch_user_agent", "AuraFlowBot/0.1 (+http://localhost)"
        )
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=self.timeout_s)

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def fetch(
        self,
        urls: list[str] | Iterable[str],
        *,
        concurrency: int | None = None,
        timeout_s: float | None = None,
        max_bytes: int | None = None,
    ) -> list[RawPage]:
        """并发抓取；返回顺序与输入一致。"""
        targets = [url for url in urls if url]
        if not targets:
            return []
        limit = max(1, concurrency or self.concurrency)
        timeout = timeout_s if timeout_s is not None else self.timeout_s
        byte_limit = max_bytes or self.max_bytes
        semaphore = asyncio.Semaphore(limit)

        async def one(url: str) -> RawPage:
            async with semaphore:
                return await self._fetch_one(url, timeout_s=timeout, max_bytes=byte_limit)

        return list(await asyncio.gather(*(one(url) for url in targets)))

    async def _fetch_one(self, url: str, *, timeout_s: float, max_bytes: int) -> RawPage:
        started = time.perf_counter()

        def elapsed_ms() -> int:
            return int((time.perf_counter() - started) * 1000)

        try:
            async with self._client.stream(
                "GET",
                url,
                timeout=timeout_s,
                follow_redirects=True,
                headers={"User-Agent": self.user_agent},
            ) as response:
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(body) + len(chunk) > max_bytes:
                        return RawPage(
                            url=url,
                            status=response.status_code,
                            fetch_ms=elapsed_ms(),
                            error="max_bytes_exceeded",
                        )
                    body.extend(chunk)

                if response.status_code >= 400:
                    return RawPage(
                        url=url,
                        status=response.status_code,
                        fetch_ms=elapsed_ms(),
                        error=f"http_{response.status_code}",
                    )

                encoding = response.charset_encoding or "utf-8"
                return RawPage(
                    url=url,
                    html=bytes(body).decode(encoding, errors="replace"),
                    status=response.status_code,
                    fetch_ms=elapsed_ms(),
                )
        except (httpx.HTTPError, TimeoutError) as exc:
            logger.warning(
                "fetch_failed",
                extra={"event": "fetch_failed", "error_type": type(exc).__name__},
            )
            return RawPage(
                url=url,
                status=0,
                fetch_ms=elapsed_ms(),
                error=f"{type(exc).__name__}: {exc}"[:300],
            )
