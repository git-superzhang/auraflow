"""P0 验收：VectorIndex 抽象 + Numpy 后端（10k build/query 正确性与 p50<5ms）。
依赖：numpy；仅测 infra 层，不触碰路由与数据库。
关系：对应 docs/03-模块/向量层.md §11 P0；P4 增加 Hnswlib 后端时复用同组语义用例。
"""

from __future__ import annotations

import time

import numpy as np
import pytest

from app.infra.vector_index import IndexItem, NumpyIndex, create_index

DIM = 1024
TASK_IDS = {("default", "general_chat"): 0, ("default", "doc_qa"): 1}
TENANT = "default"


def _unit(rng: np.random.Generator) -> np.ndarray:
    vec = rng.normal(size=DIM).astype(np.float32)
    return vec / np.linalg.norm(vec)


def _items(
    rng: np.random.Generator, n: int, *, task: str, label: str, prefix: str
) -> list[IndexItem]:
    return [
        IndexItem(id=f"{prefix}-{i}", task=task, label=label, vector=_unit(rng))
        for i in range(n)
    ]


def test_build_query_hits_exact_item_and_sorts() -> None:
    rng = np.random.default_rng(42)
    items = _items(rng, 1500, task="general_chat", label="code", prefix="a") + _items(
        rng, 1500, task="doc_qa", label="chat", prefix="b"
    )
    index = NumpyIndex(DIM)
    index.build(items, TASK_IDS)

    target = items[1234]
    got = index.query(target.vector, TENANT, "general_chat", 5)

    assert got and got[0].id == target.id
    assert got[0].sim == pytest.approx(1.0, abs=1e-5)
    sims = [neighbor.sim for neighbor in got]
    assert sims == sorted(sims, reverse=True)
    assert all(neighbor.label == "code" for neighbor in got)


def test_task_isolation_and_unknown_task() -> None:
    rng = np.random.default_rng(7)
    items = _items(rng, 300, task="general_chat", label="code", prefix="a") + _items(
        rng, 300, task="doc_qa", label="chat", prefix="b"
    )
    index = NumpyIndex(DIM)
    index.build(items, TASK_IDS)

    got = index.query(_unit(rng), TENANT, "doc_qa", 10)
    assert got and all(neighbor.id.startswith("b-") for neighbor in got)
    assert index.query(_unit(rng), TENANT, "missing-task", 10) == []


def test_add_is_idempotent_and_remove() -> None:
    rng = np.random.default_rng(11)
    first = _items(rng, 1, task="general_chat", label="chat", prefix="a")[0]
    second = _items(rng, 1, task="general_chat", label="chat", prefix="c")[0]

    index = NumpyIndex(DIM)
    index.build([first], TASK_IDS)
    index.add([first], TASK_IDS)  # 同 id 再来一次应被跳过
    assert len(index.query(first.vector, TENANT, "general_chat", 10)) == 1

    index.add([second], TASK_IDS)
    assert len(index.query(second.vector, TENANT, "general_chat", 10)) == 2

    index.remove([second.id])
    ids = [neighbor.id for neighbor in index.query(second.vector, TENANT, "general_chat", 10)]
    assert ids == [first.id]


def test_save_load_roundtrip(tmp_path) -> None:
    rng = np.random.default_rng(13)
    items = _items(rng, 500, task="general_chat", label="code", prefix="a") + _items(
        rng, 200, task="doc_qa", label="chat", prefix="b"
    )
    index = NumpyIndex(DIM)
    index.build(items, TASK_IDS)
    cache = tmp_path / "emb_index.bin"
    index.save_ann(cache)

    restored = NumpyIndex(DIM)
    restored.load_ann(cache)

    target = items[321]
    assert restored.query(target.vector, TENANT, "general_chat", 3)[0].id == target.id
    assert len(restored.query(_unit(rng), TENANT, "doc_qa", 50)) == 50


def test_create_index_numpy_and_unknown_backend() -> None:
    assert isinstance(create_index("numpy", 16), NumpyIndex)
    with pytest.raises(ValueError):
        create_index("bogus", 16)


def test_tenant_task_isolation_zero_cross() -> None:
    """双租户 × 双 task 各 5 条，互查 20 次，结果绝不跨组合。"""
    rng = np.random.default_rng(2026)
    tenants = ["tenant_a", "tenant_b"]
    tasks = ["general_chat", "doc_qa"]
    task_ids = {
        (tenant, task): position
        for position, (tenant, task) in enumerate(
            (tenant, task) for tenant in tenants for task in tasks
        )
    }
    items: list[IndexItem] = []
    labels: dict[tuple[str, str], str] = {}
    for tenant in tenants:
        for task in tasks:
            prefix = f"{tenant}-{task}"
            labels[(tenant, task)] = prefix
            items.extend(
                IndexItem(
                    id=f"{prefix}-{index}",
                    tenant=tenant,
                    task=task,
                    label=prefix,
                    vector=_unit(rng),
                )
                for index in range(5)
            )
    index = NumpyIndex(DIM)
    index.build(items, task_ids)

    for _ in range(20):
        for tenant in tenants:
            for task in tasks:
                query = _unit(rng)
                got = index.query(query, tenant, task, 50)
                assert got and all(
                    neighbor.label == labels[(tenant, task)] for neighbor in got
                )
                assert len(got) == 5


def test_single_sample_query_is_not_a_gap_hit() -> None:
    """仅 1 条样本时可检索到，但调用方应因 top2 缺失判 miss（gap 不再伪造）。"""
    rng = np.random.default_rng(5)
    only = _items(rng, 1, task="general_chat", label="chat", prefix="only")[0]
    index = NumpyIndex(DIM)
    index.build([only], {("default", "general_chat"): 0})

    got = index.query(only.vector, "default", "general_chat", 10)
    assert len(got) == 1 and got[0].sim == pytest.approx(1.0, abs=1e-5)


def test_query_p50_under_5ms_on_10k() -> None:
    rng = np.random.default_rng(99)
    items = _items(rng, 10000, task="general_chat", label="chat", prefix="x")
    index = NumpyIndex(DIM)
    started = time.perf_counter()
    index.build(items, {("default", "general_chat"): 0})
    build_ms = (time.perf_counter() - started) * 1000

    queries = [_unit(rng) for _ in range(200)]

    # build 后的首次查询单独记录，不混入稳态样本；build 与 query 生成均不计时。
    started = time.perf_counter()
    index.query(queries[0], TENANT, "general_chat", 10)
    cold_ms = (time.perf_counter() - started) * 1000

    for query in queries[1:11]:
        index.query(query, TENANT, "general_chat", 10)  # 预热，不计入稳态样本

    samples: list[float] = []
    for query in queries[11:]:
        started = time.perf_counter()
        index.query(query, TENANT, "general_chat", 10)
        samples.append((time.perf_counter() - started) * 1000)

    p50 = float(np.percentile(samples, 50))
    p95 = float(np.percentile(samples, 95))
    assert p50 < 5.0, (
        f"10k 稳态查询 p50={p50:.2f}ms，超出 5ms 预算；"
        f"p95={p95:.2f}ms，build={build_ms:.2f}ms，build 后首查={cold_ms:.2f}ms"
    )
