"""P1 验收：VectorLayer 黑名单/向量命中/阈值拦截/异常降级。
依赖：numpy + 临时 VectorStore；用 FakeEmbedder 隔离外部向量化。
关系：对应 docs/03-模块/向量层.md §11 P1；RouterService 接入用例见 test_vector_router.py。
"""

from __future__ import annotations

import asyncio
import base64

import numpy as np
import pytest

from app.config import Config
from app.infra.vector_index import create_index
from app.infra.vector_layer import VectorLayer
from app.infra.vector_store import VectorStore

DIM = 2
TASK = "general_chat"


def _unit(values: list[float]) -> np.ndarray:
    arr = np.asarray(values, dtype=np.float32)
    arr = np.pad(arr, (0, max(0, DIM - arr.size)))
    return arr / np.linalg.norm(arr)


class FakeEmbedder:
    """固定文本→向量映射；记录调用次数以验证黑名单短路。"""

    def __init__(self, mapping: dict[str, list[float]]) -> None:
        self.mapping = {text: _unit(vec) for text, vec in mapping.items()}
        self.calls = 0
        self.fail: Exception | None = None

    async def embed(self, texts: list[str], *, model: str | None = None) -> list[np.ndarray]:
        self.calls += 1
        if self.fail is not None:
            raise self.fail
        return [self.mapping[text] for text in texts]

    async def embed_query(self, text: str, *, model: str | None = None) -> np.ndarray:
        return (await self.embed([text], model=model))[0]

    async def embed_sample(self, text: str, *, model: str | None = None) -> np.ndarray:
        return (await self.embed([text], model=model))[0]


def _build(
    tmp_path, samples: list[dict[str, object]], mapping: dict[str, list[float]]
) -> tuple[VectorLayer, VectorStore, FakeEmbedder]:
    cfg = Config()
    store = VectorStore(tmp_path / "vector", cfg)
    store.load()
    store.upsert_task(TASK, tenant="default", label_set=["chat", "code", "search"])
    for index, sample in enumerate(samples):
        store.append(
            {
                "id": str(sample.get("id", f"s{index}")),
                "tenant": str(sample.get("tenant", "default")),
                "task": TASK,
                "text": str(sample.get("text", f"t{index}")),
                "text_hash": str(sample.get("hash", f"h{index}")),
                "label": str(sample["label"]),
                "vector": sample["vector"],
                **(
                    {"embedding_model": sample["embedding_model"]}
                    if sample.get("embedding_model") else {}
                ),
                **({"protected": True} if sample.get("protected") else {}),
            }
        )
    embedder = FakeEmbedder(mapping)
    layer = VectorLayer(embedder, store, create_index("numpy", DIM), cfg)
    asyncio.run(layer.ensure_index())
    return layer, store, embedder


def test_vector_hit_returns_label(tmp_path) -> None:
    vec = [1.0, 0.0]
    layer, _, _ = _build(
        tmp_path,
        [
            {"label": "code", "vector": vec, "id": "v1"},
            {"label": "chat", "vector": [0.0, 1.0], "id": "v2"},
        ],
        {"写一个快排": vec},
    )

    hit = asyncio.run(layer.route("写一个快排", TASK))

    assert hit is not None
    assert hit.label == "code"
    assert hit.source == "vector"
    assert hit.vector_id == "v1"
    assert hit.sim == pytest.approx(1.0, abs=1e-5)


def test_router_vector_model_mismatch_disables_recall_and_writeback(tmp_path) -> None:
    layer, _, embedder = _build(
        tmp_path,
        [{"label": "code", "vector": [1.0, 0.0], "embedding_model": "other-model"}],
        {"写一个快排": [1.0, 0.0]},
    )

    assert layer.compatibility_error is not None
    assert layer.compatibility_status()["reembed_implemented"] is True  # A6 实现了路由样本重嵌
    assert asyncio.run(layer.route("写一个快排", TASK)) is None
    assert embedder.calls == 0
    with pytest.raises(Exception):
        asyncio.run(layer.embed_for_index("新样本"))


def test_router_vector_dim_mismatch_disables_recall(tmp_path) -> None:
    cfg = Config()
    store = VectorStore(tmp_path / "vector", cfg)
    store.load()
    store.upsert_task(TASK, tenant="default", label_set=["chat", "code"])
    store.append({
        "id": "dim3", "tenant": "default", "task": TASK, "text": "old",
        "text_hash": "dim3", "label": "code", "vector": [1.0, 0.0, 0.0],
    })
    embedder = FakeEmbedder({})
    # 索引声明 2 维，旧样本实际 3 维：不得构建/查询混合空间。
    layer = VectorLayer(embedder, store, create_index("numpy", 2), cfg)
    asyncio.run(layer.ensure_index())

    assert layer.compatibility_error is not None
    assert asyncio.run(layer.route("old", TASK)) is None
    assert embedder.calls == 0


def test_blacklist_short_circuits_embedding(tmp_path) -> None:
    layer, store, embedder = _build(tmp_path, [], {})
    store.blacklist_upsert(tenant="default", task=TASK, normalized="你是谁", label="chat")

    hit = asyncio.run(layer.route("  你是谁  ", TASK))

    assert hit is not None
    assert hit.source == "blacklist"
    assert hit.label == "chat"
    assert embedder.calls == 0  # 黑名单命中不应触发向量化


def test_low_similarity_falls_through(tmp_path) -> None:
    layer, _, _ = _build(
        tmp_path,
        [{"label": "code", "vector": [1.0, 0.0]}],
        {"无关问题": [0.0, 1.0]},  # 正交，相似度≈0
    )

    assert asyncio.run(layer.route("无关问题", TASK)) is None


def test_small_gap_falls_through(tmp_path) -> None:
    layer, _, _ = _build(
        tmp_path,
        [
            {"label": "code", "vector": [1.0, 0.0], "id": "a"},
            {"label": "chat", "vector": [0.999, 0.0447], "id": "b"},  # 与 a 余弦≈0.999
        ],
        {"查询": [1.0, 0.0]},
    )

    assert asyncio.run(layer.route("查询", TASK)) is None


def test_override_sample_wins(tmp_path) -> None:
    layer, store, _ = _build(
        tmp_path,
        [{"label": "chat", "vector": [1.0, 0.0], "id": "auto"}],
        {"查询": [1.0, 0.0]},
    )
    store.append_override(
        {"id": "override", "task": TASK, "text": "查询", "label": "code", "vector": [0.9, 0.435]}
    )
    asyncio.run(layer.ensure_index())

    hit = asyncio.run(layer.route("查询", TASK))

    assert hit is not None
    assert hit.label == "code"  # override 优先于相似度更高的 auto 样本
    assert hit.override is True


def test_disabled_task_is_skipped(tmp_path) -> None:
    layer, store, embedder = _build(
        tmp_path,
        [{"label": "code", "vector": [1.0, 0.0]}],
        {"查询": [1.0, 0.0]},
    )
    store.set_enabled(TASK, False)

    assert asyncio.run(layer.route("查询", TASK)) is None
    assert embedder.calls == 0


def test_embedding_failure_is_silent(tmp_path) -> None:
    layer, _, embedder = _build(
        tmp_path,
        [{"label": "code", "vector": [1.0, 0.0]}],
        {"查询": [1.0, 0.0]},
    )
    embedder.fail = RuntimeError("ollama down")

    assert asyncio.run(layer.route("查询", TASK)) is None


def test_route_tenant_mismatch_never_hits(tmp_path) -> None:
    """同 task 不同 tenant 的样本互不可见，避免跨租户命中。"""
    layer, _, _ = _build(
        tmp_path,
        [
            {"label": "code", "vector": [1.0, 0.0], "id": "a"},
            {"label": "chat", "vector": [0.0, 1.0], "id": "b"},
        ],
        {"查询": [1.0, 0.0]},
    )

    assert asyncio.run(layer.route("查询", TASK, tenant="other")) is None
    assert asyncio.run(layer.route("查询", TASK, tenant="default")) is not None


def test_single_sample_hits_with_margin(tmp_path) -> None:
    """索引仅 1 条时无 top2：sim ≥ sim_th + single_hit_margin 即可命中，避免冷态 task 永远 miss。"""
    layer, _, _ = _build(
        tmp_path,
        [{"label": "code", "vector": [1.0, 0.0], "id": "only"}],
        {"查询": [1.0, 0.0]},
    )

    hit = asyncio.run(layer.route("查询", TASK))

    assert hit is not None and hit.label == "code"
    assert hit.candidate_count == 1 and hit.gap == 0.0
    assert layer.last_stats()["miss_reason"] == ""


def test_single_sample_below_margin_falls_through(tmp_path) -> None:
    """单候选相似度高于 sim_th 但未达 sim_th + margin 时仍降级。"""
    layer, _, _ = _build(
        tmp_path,
        [{"label": "code", "vector": [1.0, 0.0], "id": "only"}],
        {"查询": [0.84, 0.5426]},  # cos ≈ 0.84，高于 0.83 但低于 0.86
    )

    assert asyncio.run(layer.route("查询", TASK)) is None
    assert layer.last_stats()["miss_reason"] == "single_candidate_below_margin"


def test_base64_vector_is_decoded(tmp_path) -> None:
    vec = np.asarray([1.0, 0.0], dtype="<f4")
    encoded = base64.b64encode(vec.tobytes()).decode("ascii")
    layer, _, _ = _build(
        tmp_path,
        [
            {"label": "search", "vector": encoded, "id": "b64"},
            {"label": "chat", "vector": [0.0, 1.0], "id": "other"},
        ],
        {"最新新闻": [1.0, 0.0]},
    )

    hit = asyncio.run(layer.route("最新新闻", TASK))

    assert hit is not None
    assert hit.label == "search"
    assert hit.vector_id == "b64"
