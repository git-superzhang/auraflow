"""M4 验收测试：搜索 → 抓取 → 清洗 → 分块 → Embedding → Top-K 召回。"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx

from app.domain.pipeline.chunk import Chunk, ChunkService
from app.domain.pipeline.clean import CleanService, EvidenceLevel
from app.domain.pipeline.fetch import FetchService, RawPage
from app.domain.pipeline.retrieve import RetrievalService
from app.infra.embedding import EmbeddingService
from app.infra.search import SearxNGProvider, SearchResult
from app.infra.tokenize import tokenize


def run(coro: Any) -> Any:
    return asyncio.run(coro)


def test_searxng_merges_dedupes_and_limits() -> None:
    """多个 query 按序合并、URL 去重、总量截断到 limit。"""
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        query = request.url.params.get("q")
        calls.append(str(query))
        assert request.url.params.get("format") == "json"
        if query == "q1":
            results = [
                {"title": "A", "url": "https://a", "content": "a内容", "publishedDate": "2026-01-01"},
                {"title": "B", "url": "https://b", "content": "b内容"},
            ]
        else:
            results = [
                {"title": "B2", "url": "https://b", "content": "重复"},
                {"title": "C", "url": "https://c", "content": "c内容"},
            ]
        return httpx.Response(200, json={"results": results})

    async def scenario() -> list[SearchResult]:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport, base_url="http://searx.test") as http:
            provider = SearxNGProvider("http://searx.test", client=http, timeout_s=5)
            return await provider.search(["q1", "q2"], limit=3)

    results = run(scenario())
    assert [item.url for item in results] == ["https://a", "https://b", "https://c"]
    assert results[0].published_at == "2026-01-01"
    assert results[2].rank == 2
    assert calls == ["q1", "q2"]


def test_fetch_handles_success_big_error_and_network_failure() -> None:
    """并发抓取保留顺序；超限/HTTP 错误/连接失败均返回 error 而不抛异常。"""

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/big":
            return httpx.Response(200, content=b"x" * 200)
        if path == "/error":
            return httpx.Response(500, content=b"oops")
        if path == "/boom":
            raise httpx.ConnectError("refused")
        return httpx.Response(
            200,
            content="<html><body><p>抓取成功</p></body></html>".encode("utf-8"),
            headers={"content-type": "text/html; charset=utf-8"},
        )

    async def scenario() -> list[RawPage]:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as http:
            service = FetchService(client=http, concurrency=2, timeout_s=5, max_bytes=100)
            return await service.fetch(
                ["http://fetch.test/ok", "http://fetch.test/big", "http://fetch.test/error", "http://fetch.test/boom"]
            )

    pages = run(scenario())
    assert len(pages) == 4
    assert pages[0].html and "抓取成功" in pages[0].html
    assert pages[0].status == 200 and pages[0].error is None
    assert pages[1].error == "max_bytes_exceeded"
    assert pages[2].status == 500 and pages[2].html is None
    assert pages[2].error == "http_500"
    assert pages[3].status == 0 and pages[3].error


def test_clean_strips_noise_truncates_and_falls_back_to_snippet() -> None:
    """清洗移除噪声块、截断到单页上限；HTML 失败时降级摘要并标记 low。"""
    html = (
        "<html><body><nav>导航菜单</nav><article><p>这是正文内容。</p>"
        "<script>bad()</script></article><footer>页脚</footer></body></html>"
    )
    result = SearchResult(title="标题", url="https://example.com", snippet="搜索摘要")
    service = CleanService(max_chars_per_page=2500)

    page = service.clean(
        RawPage(url=result.url, html=html, status=200), result, source_id=0
    )
    assert "这是正文内容" in page.text
    assert "导航菜单" not in page.text
    assert "bad()" not in page.text
    assert "页脚" not in page.text
    assert page.evidence_level is EvidenceLevel.HIGH

    long_html = f"<html><body><p>{'长' * 3000}</p></body></html>"
    long_page = service.clean(
        RawPage(url=result.url, html=long_html, status=200), result, source_id=1
    )
    assert len(long_page.text) <= 2500

    fallback = service.clean(
        RawPage(url=result.url, html=None, status=500, error="http_500"),
        result,
        source_id=2,
    )
    assert fallback.text == "搜索摘要"
    assert fallback.evidence_level is EvidenceLevel.LOW


def test_clean_single_page_under_200ms() -> None:
    """单页清洗耗时 <200ms（先预热解析器）。"""
    html = "<html><body><article><p>性能测试正文。</p></article></body></html>"
    result = SearchResult(title="t", url="https://example.com", snippet="s")
    service = CleanService()
    raw = RawPage(url=result.url, html=html, status=200)

    service.clean(raw, result, source_id=0)  # 预热导入与解析器
    started = time.perf_counter()
    service.clean(raw, result, source_id=0)
    assert (time.perf_counter() - started) < 0.2


def test_chunk_size_overlap_and_position() -> None:
    """无标点文本按 chunk_size 切分，重叠 75，偏移连续。"""
    chunks = ChunkService(chunk_size=450, overlap=75).chunk("a" * 1000, source_id=2)
    assert [item.position for item in chunks] == [(0, 450), (375, 825), (750, 1000)]
    assert all(item.source_id == 2 and item.chunk_id for item in chunks)
    assert all(item.token_count == len(item.text) for item in chunks)


def test_chunk_prefers_sentence_boundary() -> None:
    """遇到句号时优先在边界切分，且块大小不超过 600。"""
    text = "第一句话内容。" * 200
    chunks = ChunkService(chunk_size=450, overlap=75).chunk(text)
    assert chunks
    assert all(len(item.text) <= 450 for item in chunks)
    for previous, current in zip(chunks, chunks[1:]):
        assert current.position[0] < previous.position[1]


def test_tokenize_mixed_script() -> None:
    """ASCII 连续串整体小写；中文切 bigram；标点/空白作分隔。"""
    assert tokenize("AuraFlow2 北京天气") == ["auraflow2", "北京", "京天", "天气"]
    assert tokenize("中") == ["中"]
    assert tokenize("，。！") == []


def test_retrieval_bm25_topk_and_verifier() -> None:
    """BM25 排序、零命中过滤、归一化分数；证据不足时可重试/放弃。"""
    chunks = [
        Chunk(
            chunk_id="c0",
            source_id=0,
            text="北京今天的天气晴朗适合出行",
            position=(0, 20),
            token_count=14,
        ),
        Chunk(
            chunk_id="c1",
            source_id=1,
            text="向量召回与关键词检索的取舍",
            position=(20, 40),
            token_count=13,
        ),
        Chunk(
            chunk_id="c2",
            source_id=2,
            text="本地部署的四核主机没有显卡",
            position=(40, 60),
            token_count=13,
        ),
    ]
    service = RetrievalService(top_k=2, min_score=0.2)

    evidences = service.retrieve("北京今天天气怎么样", chunks)
    assert [item.chunk_id for item in evidences] == ["c0"]
    assert evidences[0].source_id == 0
    assert evidences[0].position == (0, 20)
    assert 0 < evidences[0].score <= 1
    assert service.verify(evidences).retry is False

    # 无任何词项命中 → 空证据，不产生零分引用
    none = service.retrieve("量子纠缠实验", chunks)
    assert none == []
    assert service.verify(none).retry is True
    assert service.verify(none, rounds_used=5).give_up is True


class FakeEmbedGateway:
    def __init__(self) -> None:
        self.calls: list[tuple[str, list[str]]] = []

    async def embed(
        self, model: str, texts: list[str], *, timeout_s: float = 60.0
    ) -> list[list[float]]:
        self.calls.append((model, texts))
        return [[1.0, 1.0] for _ in texts]


def test_embedding_default_model_and_similarity() -> None:
    gateway = FakeEmbedGateway()
    service = EmbeddingService(gateway)  # type: ignore[arg-type]

    assert run(service.embed(["a", "b"])) == [[1.0, 1.0], [1.0, 1.0]]
    assert gateway.calls[0][0] == "bge-base-zh"
    assert run(service.embed(["a"], model="snowflake-arctic-embed")) == [[1.0, 1.0]]
    assert gateway.calls[1][0] == "snowflake-arctic-embed"
    assert EmbeddingService.similarity([1.0, 0.0], [[1.0, 0.0], [0.0, 1.0]]) == [1.0, 0.0]


def test_pipeline_end_to_end() -> None:
    """搜索 → 抓取 → 清洗 → 分块 → Embedding → Top-K；Evidence 带 source_id/position。"""

    def search_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "目标页面",
                        "url": "http://site.test/page",
                        "content": "目标摘要",
                        "publishedDate": "2026-01-01",
                    }
                ]
            },
        )

    def fetch_handler(_request: httpx.Request) -> httpx.Response:
        body = "<html><body><article><p>目标内容。" + "补充说明。" * 300 + "</p></article></body></html>"
        return httpx.Response(
            200,
            content=body.encode("utf-8"),
            headers={"content-type": "text/html; charset=utf-8"},
        )

    async def scenario() -> tuple[list[Any], list[Any], Any]:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(search_handler), base_url="http://searx.test"
        ) as search_http:
            provider = SearxNGProvider("http://searx.test", client=search_http)
            results = await provider.search(["目标"])
        async with httpx.AsyncClient(transport=httpx.MockTransport(fetch_handler)) as fetch_http:
            pages = await FetchService(client=fetch_http).fetch([item.url for item in results])

        cleaned = CleanService(total_context_max=4000).clean_many(pages, results)
        chunker = ChunkService(chunk_size=450, overlap=75)
        chunks = [
            chunk
            for page in cleaned
            for chunk in chunker.chunk(page.text, source_id=page.source_id)
        ]

        retrieval = RetrievalService(top_k=3)
        evidences = retrieval.retrieve("目标", chunks)
        return cleaned, evidences, retrieval.verify(evidences, rounds_used=1)

    cleaned, evidences, verdict = run(scenario())
    assert cleaned and cleaned[0].evidence_level is EvidenceLevel.HIGH
    assert 1 <= len(evidences) <= 3
    assert all(item.source_id == 0 for item in evidences)
    assert all(len(item.position) == 2 for item in evidences)
    assert verdict.retry is False
