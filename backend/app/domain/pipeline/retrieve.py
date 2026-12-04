"""BM25 召回与证据校验（docs/03-模块/搜索管线.md §3.4、§9）。

网页分块只用于当轮召回、不落库，语料规模通常 <20 块；此时字符 bigram + BM25
的纯计算打分是毫秒级，无需为单轮语料调用 Embedding，CPU 留给生成模型。

只返回 Top2~3 片段（Evidence），不返回整篇网页；相关性不足时触发改写重搜
（`search.max_rounds > 1` 时生效），仍不足则放弃并由 Agent 降级本地直答。
"""

from __future__ import annotations

import math
from collections import Counter

from pydantic import BaseModel

from app.config import get_config
from app.domain.pipeline.chunk import Chunk
from app.infra.tokenize import tokenize

# BM25 标准参数：k1 控制词频饱和，b 控制文档长度归一化强度
K1 = 1.2
B = 0.75


class Evidence(BaseModel):
    """召回证据（docs/01-产品/术语表.md §5）。

    `score` 为归一化后的相关度（0~1，BM25 原始分经 `raw/(raw+1)` 单调压缩），
    因此可以直接与 `search.retrieval.min_score` 比较。
    """

    chunk_id: str
    source_id: int
    text: str
    score: float
    position: tuple[int, int]


class Verdict(BaseModel):
    retry: bool = False
    give_up: bool = False
    reason: str = "ok"


def normalize_score(raw: float) -> float:
    """BM25 原始分压缩到 0~1：`raw/(raw+1)`，单调递增且无上界截断。"""
    if raw <= 0:
        return 0.0
    return raw / (raw + 1.0)


class Verifier:
    """召回相关性校验：最大得分低于阈值即视为证据不足。"""

    def __init__(self, min_score: float | None = None, max_rounds: int | None = None) -> None:
        cfg = get_config()
        self.min_score = min_score if min_score is not None else cfg.get_float(
            "search.retrieval.min_score", 0.35
        )
        self.max_rounds = max_rounds or cfg.get_int("search.max_rounds", 1)

    def check(
        self,
        evidences: list[Evidence],
        *,
        rounds_used: int = 0,
    ) -> Verdict:
        if not evidences or max(item.score for item in evidences) < self.min_score:
            if rounds_used >= self.max_rounds:
                return Verdict(retry=False, give_up=True, reason="evidence_insufficient")
            return Verdict(retry=True, reason="evidence_insufficient")
        return Verdict(retry=False, reason="ok")


class RetrievalService:
    """BM25 Top-K 召回（字符 bigram + ASCII 整词）。"""

    def __init__(
        self,
        *,
        top_k: int | None = None,
        min_score: float | None = None,
        verifier: Verifier | None = None,
    ) -> None:
        cfg = get_config()
        self.top_k = top_k or cfg.get_int("search.retrieval.top_k", 3)
        self.verifier = verifier or Verifier(min_score=min_score)

    def retrieve(
        self,
        query: str,
        chunks: list[Chunk],
        *,
        top_k: int | None = None,
    ) -> list[Evidence]:
        """按 BM25 降序取 Top-K；无任何词项命中的分块直接丢弃。"""
        limit = max(1, top_k or self.top_k)
        query_terms = set(tokenize(query))
        if not query_terms or not chunks:
            return []

        docs = [tokenize(chunk.text) for chunk in chunks]
        valid = [(chunk, tokens) for chunk, tokens in zip(chunks, docs) if tokens]
        if not valid:
            return []

        total = len(valid)
        avgdl = sum(len(tokens) for _, tokens in valid) / total
        df: Counter[str] = Counter()
        for _, tokens in valid:
            df.update(set(tokens))

        scored: list[tuple[float, Chunk]] = []
        for chunk, tokens in valid:
            tf = Counter(tokens)
            length = len(tokens)
            score = 0.0
            for term in query_terms:
                freq = tf.get(term, 0)
                if not freq:
                    continue
                idf = math.log(1 + (total - df[term] + 0.5) / (df[term] + 0.5))
                score += idf * freq * (K1 + 1) / (freq + K1 * (1 - B + B * length / avgdl))
            if score > 0:
                scored.append((score, chunk))

        scored.sort(key=lambda item: item[0], reverse=True)
        return [
            Evidence(
                chunk_id=chunk.chunk_id,
                source_id=chunk.source_id,
                text=chunk.text,
                score=round(normalize_score(score), 4),
                position=chunk.position,
            )
            for score, chunk in scored[:limit]
        ]

    def verify(self, evidences: list[Evidence], *, rounds_used: int = 0) -> Verdict:
        return self.verifier.check(evidences, rounds_used=rounds_used)
