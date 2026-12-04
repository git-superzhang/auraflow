"""WebSearchSkill：联网搜索技能（P7 §8）。

把 general_chat 里内联的 Fetch/Clean/Chunk/Retrieve/Verifier 抽成可复用 Skill。
Agent 不 import FastAPI/SQLAlchemy，只调用 Skill。

典型用法：
    skill = WebSearchSkill(deps)
    evidences, citations = await skill.run(query, queries=[], max_rounds=1)
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from typing import Any

from app.config import get_config
from app.domain.config_errors import ConfigMissingError
from app.domain.pipeline.chunk import ChunkService
from app.domain.pipeline.clean import CleanService, CleanedPage
from app.domain.pipeline.fetch import FetchService
from app.domain.pipeline.retrieve import Evidence, RetrievalService, Verifier
from app.infra.search import SearchError

logger = logging.getLogger(__name__)


@dataclass
class WebSearchResult:
    evidences: list[Evidence] = field(default_factory=list)
    citations: list[Any] = field(default_factory=list)
    debug: list[dict[str, Any]] = field(default_factory=list)
    degraded: bool = False
    rounds_used: int = 0


class WebSearchSkill:
    """联网搜索技能。

    把「搜索 → 抓取 → 清洗 → 切分 → 召回 → 校验」串成一条流水线，
    暴露给 general_chat 和 web_search Agent 共用。
    """

    def __init__(
        self,
        deps: Any,
        *,
        emit: Callable[[str, dict[str, Any]], Coroutine[Any, Any, Any]] | None = None,
        cancelled: Callable[[], bool] | None = None,
        search_provider: Any | None = None,
    ) -> None:
        self.deps = deps
        self._emit = emit
        self._cancelled = cancelled
        # P8：允许调用方注入搜索服务（如编排配置的 SearXNG 地址），不再只依赖全局 settings
        self._search_provider = search_provider
        cfg = get_config()

        settings = getattr(deps, "runtime_settings", None) or get_runtime_settings_local()
        sp = settings.search

        fetch_service = getattr(deps, "fetch_service", None)
        self.fetch = fetch_service or FetchService(
            concurrency=sp.fetch_concurrency, timeout_s=sp.fetch_timeout_s
        )
        self._owns_fetch = fetch_service is None

        deps_clean = getattr(deps, "clean_service", None)
        self.clean = deps_clean or CleanService(
            max_chars_per_page=sp.clean_max_chars_per_page,
            min_chars_per_page=sp.clean_min_chars_per_page,
            total_context_max=sp.clean_total_context_max,
        )

        deps_chunk = getattr(deps, "chunk_service", None)
        self.chunk = deps_chunk or ChunkService(chunk_size=sp.chunk_size, overlap=sp.chunk_overlap)

        deps_retrieval = getattr(deps, "retrieval_service", None)
        self.retrieval = deps_retrieval or RetrievalService(
            top_k=sp.retrieval_top_k,
            min_score=sp.retrieval_min_score,
            verifier=Verifier(min_score=sp.retrieval_min_score, max_rounds=sp.max_rounds),
        )
        self.sp = sp

    def _canceled(self) -> bool:
        if self._cancelled:
            return self._cancelled()
        return False

    async def _emit_debug(self, stage: str, message: str, **fields: Any) -> None:
        if self._emit:
            await self._emit("debug", {"stage": stage, "message": message, **fields})

    async def run(
        self,
        query: str,
        *,
        queries: list[str] | None = None,
        max_rounds: int | None = None,
    ) -> WebSearchResult:
        """执行联网搜索管线，返回证据 + 引用。"""
        search = self._search_provider or getattr(self.deps, "search_service", None)
        if search is None:
            raise ConfigMissingError(
                "未配置搜索服务：请在 Agent 配置实例或编排步骤参数中填写 `searxng_base_url`"
            )

        rounds = max_rounds or max(1, getattr(self.sp, "max_rounds", 1))
        round_queries = list(queries) if queries else [query]
        debug_log: list[dict[str, Any]] = []

        try:
            verdict_ok = False
            evidences: list[Evidence] = []
            page_map: dict[int, CleanedPage] = {}

            for round_no in range(1, rounds + 1):
                if self._canceled():
                    return WebSearchResult(debug=debug_log, rounds_used=round_no)

                round_started = time.perf_counter()
                results = await search.search(round_queries, limit=self.sp.max_results)
                results = results[: self.sp.fetch_max_pages]
                await self._emit_debug(
                    "search",
                    f"第 {round_no} 轮搜索完成",
                    round=round_no,
                    queries=round_queries,
                    results=len(results),
                    ms=round((time.perf_counter() - round_started) * 1000),
                )

                if results:
                    fetch_started = time.perf_counter()
                    pages = await self.fetch.fetch([item.url for item in results])
                    failed = sum(1 for page in pages if page.error or not page.html)
                    await self._emit_debug(
                        "fetch",
                        f"抓取 {len(pages)} 页，失败 {failed}",
                        failed=failed,
                        ms=round((time.perf_counter() - fetch_started) * 1000),
                    )

                    clean_started = time.perf_counter()
                    cleaned = self.clean.clean_many(pages, results)
                    total_chars = sum(len(page.text) for page in cleaned)
                    await self._emit_debug(
                        "clean",
                        f"清洗 {len(cleaned)} 页，共 {total_chars} 字符",
                        pages=len(cleaned),
                        chars=total_chars,
                        ms=round((time.perf_counter() - clean_started) * 1000),
                    )

                    chunks: list[Any] = []
                    for page in cleaned:
                        page_map[page.source_id] = page
                        chunks.extend(self.chunk.chunk(page.text, source_id=page.source_id))
                    await self._emit_debug(
                        "chunk",
                        f"切分 {len(chunks)} 个片段",
                        chunks=len(chunks),
                    )

                    if chunks:
                        retrieve_started = time.perf_counter()
                        evidences = self.retrieval.retrieve(query, chunks)
                        await self._emit_debug(
                            "retrieve",
                            f"BM25 召回 {len(evidences)} 条证据",
                            top_k=self.sp.retrieval_top_k,
                            scores=[round(e.score, 3) for e in evidences],
                            ms=round((time.perf_counter() - retrieve_started) * 1000),
                        )

                verdict = self.retrieval.verify(evidences, rounds_used=round_no)
                verdict_ok = not verdict.retry and not verdict.give_up and bool(evidences)
                await self._emit_debug(
                    "verify",
                    "证据校验通过" if verdict_ok else "证据不足",
                    retry=verdict.retry,
                    give_up=verdict.give_up,
                )
                if verdict_ok or verdict.give_up or round_no >= rounds:
                    break
                extra = f"{query} 详细介绍"
                if extra not in round_queries:
                    round_queries = [*round_queries][:2] + [extra]
        finally:
            if self._owns_fetch:
                try:
                    await self.fetch.aclose()
                except Exception:
                    pass

        if not verdict_ok:
            return WebSearchResult(
                debug=debug_log,
                degraded=True,
                rounds_used=rounds,
            )
        citations = self._build_citations(evidences, page_map)
        return WebSearchResult(
            evidences=evidences,
            citations=citations,
            debug=debug_log,
            rounds_used=rounds,
        )

    @staticmethod
    def _build_citations(
        evidences: list[Evidence], page_map: dict[int, CleanedPage]
    ) -> list[dict[str, Any]]:
        citations: list[dict[str, Any]] = []
        seen: set[int] = set()
        for evidence in evidences:
            if evidence.source_id in seen:
                continue
            seen.add(evidence.source_id)
            page = page_map.get(evidence.source_id)
            citations.append(
                {
                    "index": len(citations) + 1,
                    "title": page.title if page else evidence.chunk_id,
                    "url": page.url if page else "",
                    "source_id": evidence.source_id,
                    "published_at": page.published_at if page else None,
                    "evidence_level": page.evidence_level.value if page else "low",
                }
            )
        return citations


def get_runtime_settings_local():
    """避免循环导入：函数内延迟导入。"""
    from app.runtime_settings import get_runtime_settings

    return get_runtime_settings()
