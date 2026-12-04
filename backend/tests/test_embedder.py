"""Embedding 双路径与向量层入库断言验收（bge-base-zh:latest / 768）。"""

from __future__ import annotations

import asyncio

import numpy as np
import pytest

from app.config import Config
from app.infra.embedding import (
    BGE_QUERY_INSTRUCT,
    EmbeddingMismatch,
    EmbeddingService,
    EmbeddingTooLong,
)
from app.infra.vector_index import create_index
from app.infra.vector_layer import VectorLayer
from app.infra.vector_store import VectorStore

TASK = "general_chat"


class _Gateway:
    def __init__(self) -> None:
        self.calls: list[tuple[str, list[str]]] = []

    async def embed(self, model: str, texts: list[str], **_kwargs) -> list[list[float]]:
        self.calls.append((model, list(texts)))
        return [[0.1] * 768 for _ in texts]

    async def decision(self, target, state, *, labels=None, timeout_s=120.0, options_override=None):
        return {"intent": "chat", "confidence": 0.8, "probabilities": {}, "fallback": False}


class _MismatchEmbedder:
    async def embed(self, texts: list[str], *, model: str | None = None) -> list[np.ndarray]:
        return [np.asarray([1.0, 0.0], dtype=np.float32) for _ in texts]

    async def embed_query(self, text: str, *, model: str | None = None) -> np.ndarray:
        return (await self.embed([text], model=model))[0]

    async def embed_sample(self, text: str, *, model: str | None = None) -> np.ndarray:
        return (await self.embed([text], model=model))[0]


class _TooLongEmbedder:
    async def embed(self, texts: list[str], *, model: str | None = None) -> list[np.ndarray]:
        raise AssertionError("超长文本不应进入底层 embedding")

    async def embed_query(self, text: str, *, model: str | None = None) -> np.ndarray:
        raise EmbeddingTooLong("too long")

    async def embed_sample(self, text: str, *, model: str | None = None) -> np.ndarray:
        raise EmbeddingTooLong("too long")


def _layer(tmp_path, embedder, dim: int) -> tuple[VectorLayer, VectorStore]:
    cfg = Config()
    store = VectorStore(tmp_path / "vector", cfg)
    store.load()
    store.upsert_task(TASK, tenant="default", label_set=["chat", "code"])
    layer = VectorLayer(embedder, store, create_index("numpy", dim), cfg)
    asyncio.run(layer.ensure_index())
    return layer, store


def test_embed_query_prefixes_but_sample_does_not() -> None:
    gateway = _Gateway()
    service = EmbeddingService(gateway, default_model="bge-base-zh:latest")  # type: ignore[arg-type]

    async def scenario() -> None:
        vector = await service.embed_query("你好", model="bge-base-zh:latest")
        await service.embed_sample("你好", model="bge-base-zh:latest")
        assert len(vector) == 768

    asyncio.run(scenario())
    assert gateway.calls[0] == ("bge-base-zh:latest", [BGE_QUERY_INSTRUCT + "你好"])
    assert gateway.calls[1] == ("bge-base-zh:latest", ["你好"])


def test_over_512_tokens_raises() -> None:
    service = EmbeddingService(_Gateway(), default_model="bge-base-zh:latest")  # type: ignore[arg-type]

    async def scenario() -> None:
        with pytest.raises(EmbeddingTooLong):
            await service.embed_query("中" * 600)
        with pytest.raises(EmbeddingTooLong):
            await service.embed_sample("中" * 600)

    asyncio.run(scenario())


def test_query_too_long_degrades_without_writing(tmp_path) -> None:
    layer, store = _layer(tmp_path, _TooLongEmbedder(), dim=2)

    assert asyncio.run(layer.route("很长的问题", TASK)) is None
    assert store.iter_items() == []


def test_writeback_rejects_dimension_mismatch(tmp_path) -> None:
    """索引 768 维但 embedding 返回 2 维：写入必须被拒并报错。"""
    layer, store = _layer(tmp_path, _MismatchEmbedder(), dim=768)

    with pytest.raises(EmbeddingMismatch):
        asyncio.run(layer.writeback("新问题", "code", {"code": 0.9}, TASK))
    assert store.iter_items() == []
