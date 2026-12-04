"""P3 验收：滑窗统计、均值−2σ 标定、clamp、三个重算时机。
依赖：临时 VectorStore；不涉及数据库与外部服务。
关系：对应 docs/03-模块/向量层.md §6 与 §11 P3；route_log 落盘见 test_vector_route_log.py。
"""

from __future__ import annotations

import pytest

from app.config import Config
from app.infra.vector_store import VectorStore

TASK = "general_chat"


def _store(tmp_path, cfg: Config) -> VectorStore:
    store = VectorStore(tmp_path / "vector", cfg)
    store.load()
    store.upsert_task(TASK, tenant="default", label_set=["chat"])
    return store


def _fill(store: VectorStore, count: int, top: float, gap: float) -> None:
    for _ in range(count):
        store.record_window(TASK, top, gap)


def test_min_window_keeps_default(tmp_path) -> None:
    cfg = Config()
    store = _store(tmp_path, cfg)

    _fill(store, cfg.get_int("vector.min_window", 100) - 1, 0.99, 0.20)

    assert store.sim_th(TASK) == pytest.approx(cfg.get_float("vector.sim_th_default", 0.82))


def test_calibrate_uses_mean_minus_2sigma(tmp_path) -> None:
    cfg = Config()
    store = _store(tmp_path, cfg)

    for index in range(200):
        store.record_window(TASK, 0.85 if index % 2 == 0 else 0.95, 0.10 if index % 2 == 0 else 0.20)

    # 均值 0.90、总体标准差 0.05 → 0.90 − 2×0.05 = 0.80
    assert store.sim_th(TASK) == pytest.approx(0.80, abs=1e-9)
    assert store.gap_th(TASK) == pytest.approx(0.05, abs=1e-9)
    raw = store._registry["tasks"][TASK]
    assert raw["last_sim_mean"] == pytest.approx(0.90, abs=1e-9)
    assert raw["last_recalc_at"].endswith("Z")  # 重算时间可追溯


def test_threshold_is_clamped(tmp_path) -> None:
    cfg = Config()

    low = _store(tmp_path / "low", cfg)
    _fill(low, 200, 0.10, 0.10)
    assert low.sim_th(TASK) == pytest.approx(cfg.get_float("vector.sim_th_floor", 0.60))

    high = _store(tmp_path / "high", cfg)
    _fill(high, 200, 0.99, 0.20)
    assert high.sim_th(TASK) == pytest.approx(cfg.get_float("vector.sim_th_ceil", 0.95))


def test_distribution_shift_recalibrates(tmp_path) -> None:
    cfg = Config()
    store = _store(tmp_path, cfg)
    for index in range(200):
        store.record_window(TASK, 0.85 if index % 2 == 0 else 0.95, 0.10 if index % 2 == 0 else 0.20)
    before = store.sim_th(TASK)

    _fill(store, cfg.get_int("vector.recalc_every", 50) * 2, 0.99, 0.20)

    assert store.sim_th(TASK) > before


def test_window_is_trimmed(tmp_path) -> None:
    cfg = Config()
    store = _store(tmp_path, cfg)
    size = cfg.get_int("vector.window_size", 500)

    _fill(store, size + 120, 0.9, 0.1)

    raw = store._registry["tasks"][TASK]
    assert len(raw["sim_window"]) == size
    assert len(raw["gap_window"]) == size


def test_confirm_forces_recalibration_and_resets_counter(tmp_path) -> None:
    cfg = Config()
    store = _store(tmp_path, cfg)
    for index in range(200):
        store.record_window(TASK, 0.85 if index % 2 == 0 else 0.95, 0.10 if index % 2 == 0 else 0.20)
    _fill(store, 5, 0.99, 0.20)
    assert store._registry["tasks"][TASK]["recalc_counter"] == 5

    store.append({"id": "x", "task": TASK, "text": "t", "text_hash": "h", "label": "chat", "vector": [1.0, 0.0]})
    store.promote("x")

    assert store._registry["tasks"][TASK]["recalc_counter"] == 0
