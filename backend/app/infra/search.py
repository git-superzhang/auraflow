"""搜索 Provider 抽象与 SearXNG 实现（docs/03-模块/搜索管线.md §4）。

SearXNG 为外部已部署服务，AuraFlow 仅通过 HTTP JSON API 调用。
"""

from __future__ import annotations

import logging
from typing import Any, Protocol
from urllib.parse import urljoin

import httpx
from pydantic import BaseModel

from app.config import get_config

logger = logging.getLogger(__name__)


class SearchResult(BaseModel):
    """搜索结果（docs/01-产品/术语表.md §5）。"""

    title: str
    url: str
    snippet: str
    published_at: str | None = None
    rank: int = 0


class SearchError(RuntimeError):
    """搜索调用失败。"""


class SearchProvider(Protocol):
    async def search(self, queries: list[str], *, limit: int = 5) -> list[SearchResult]: ...


class SearxNGProvider:
    """SearXNG JSON API 实现：`GET /search?q=...&format=json`。"""

    def __init__(
        self,
        base_url: str | None = None,
        *,
        client: httpx.AsyncClient | None = None,
        timeout_s: float | None = None,
    ) -> None:
        cfg = get_config()
        # 优先级：显式参数 > 环境变量 SEARXNG_BASE_URL > properties 占位符
        self.base_url = (
            base_url
            or cfg.searxng_base_url
            or cfg.get("search.searxng_base")
        ).rstrip("/")
        self.timeout_s = timeout_s if timeout_s is not None else cfg.get_float(
            "search.search_timeout_s", 10.0
        )
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(base_url=self.base_url, timeout=self.timeout_s)

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def search(self, queries: list[str], *, limit: int = 5) -> list[SearchResult]:
        """按序合并多个 query 的结果，按 URL 去重，总量截断到 limit。"""
        results: list[SearchResult] = []
        seen: set[str] = set()
        for query in queries:
            text = (query or "").strip()
            if not text:
                continue
            data = await self._search_one(text)
            for item in data.get("results") or []:
                if not isinstance(item, dict):
                    continue
                url = str(item.get("url") or "").strip()
                if not url or url in seen:
                    continue
                seen.add(url)
                results.append(
                    SearchResult(
                        title=str(item.get("title") or url),
                        url=url,
                        snippet=str(item.get("content") or ""),
                        published_at=item.get("publishedDate"),
                        rank=len(results),
                    )
                )
                if len(results) >= limit:
                    return results
        return results

    async def _search_one(self, query: str) -> dict[str, Any]:
        # SearXNG 对句末中文标点（？！。）+ safesearch=1 组合会返回空结果。
        # 统一清洗句末标点 + safesearch=0，提高命中率。
        q = query.strip().rstrip("。？！!?.,；;：:")
        url = urljoin(self.base_url + "/", "search")
        params = {"q": q, "format": "json", "language": "zh-CN", "safesearch": 0}
        try:
            response = await self._client.get(url, params=params, timeout=self.timeout_s)
        except (httpx.HTTPError, TimeoutError) as exc:
            raise SearchError(f"SearXNG 请求失败: {exc}") from exc
        if response.status_code >= 400:
            raise SearchError(f"SearXNG HTTP {response.status_code}: {response.text[:200]}")
        try:
            data = response.json()
        except ValueError as exc:
            raise SearchError(f"SearXNG 返回非法 JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise SearchError("SearXNG 响应格式非法")
        return data
