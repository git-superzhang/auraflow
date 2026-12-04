"""P0 验收：vector_store JSON 四文件读写与 registry/blacklist/override/emb CRUD。
依赖：app.config（阈值默认值）、app.db.base（时间戳）；不依赖数据库连接。
关系：对应 docs/03-模块/向量层.md §3.1~§3.5；P2/P3/P4 在此基础上追加回写、阈值、淘汰。
"""

from __future__ import annotations

import pytest

from app.config import Config
from app.infra.vector_store import VectorStore


@pytest.fixture
def cfg() -> Config:
    return Config()


@pytest.fixture
def store(tmp_path, cfg: Config) -> VectorStore:
    instance = VectorStore(tmp_path / "vector", cfg)
    instance.load()
    return instance


def test_cold_load_defaults(store: VectorStore, cfg: Config) -> None:
    assert store.list_tasks() == []
    assert store._registry["global_max_samples"] == cfg.get_int(
        "vector.global_max_samples", 100000
    )


def test_upsert_task_persists_and_uses_config_defaults(tmp_path, cfg: Config) -> None:
    store = VectorStore(tmp_path / "vector", cfg)
    store.load()
    created = store.upsert_task("general_chat", tenant="default", label_set=["chat", "code"])

    assert created.enabled is True
    assert created.sim_th == pytest.approx(cfg.get_float("vector.sim_th_default", 0.82))
    assert created.gap_th == pytest.approx(cfg.get_float("vector.gap_th_default", 0.06))
    assert created.max_samples == cfg.get_int("vector.max_samples_per_task", 20000)

    reloaded = VectorStore(tmp_path / "vector", cfg)
    reloaded.load()
    again = reloaded.get_task("general_chat")
    assert again is not None
    assert again.tenant == "default"
    assert again.label_set == ["chat", "code"]


def test_set_enabled_persists(tmp_path, cfg: Config) -> None:
    store = VectorStore(tmp_path / "vector", cfg)
    store.load()
    store.upsert_task("doc_qa", tenant="t1", label_set=["chat"])
    store.set_enabled("doc_qa", False)

    reloaded = VectorStore(tmp_path / "vector", cfg)
    reloaded.load()
    task = reloaded.get_task("doc_qa")
    assert task is not None and task.enabled is False


def test_blacklist_crud(store: VectorStore) -> None:
    store.blacklist_upsert(
        tenant="default", task="general_chat", normalized="你是谁", label="chat"
    )
    hit = store.blacklist_get("你是谁", tenant="default", task="general_chat")
    assert hit is not None and hit.label == "chat"

    # 同键改 label 应覆盖而非重复
    store.blacklist_upsert(
        tenant="default", task="general_chat", normalized="你是谁", label="search"
    )
    assert store.blacklist_get("你是谁", tenant="default", task="general_chat").label == "search"
    assert len(store.blacklist_list()) == 1

    # 不同 task 互不影响
    assert store.blacklist_get("你是谁", tenant="default", task="doc_qa") is None

    store.blacklist_delete(tenant="default", task="general_chat", normalized="你是谁")
    assert store.blacklist_get("你是谁", tenant="default", task="general_chat") is None


def test_override_forced_protected(store: VectorStore) -> None:
    store.append_override(
        {"id": "o1", "task": "general_chat", "text": "总结一下", "label": "summarize"}
    )
    records = store.list_overrides("general_chat")
    assert len(records) == 1
    assert records[0]["protected"] is True
    assert records[0]["source"] == "override"
    assert records[0]["status"] == "active"
    assert store.list_overrides("doc_qa") == []


def test_emb_index_dedup_and_delete(store: VectorStore) -> None:
    item = {"id": "e1", "task": "general_chat", "text_hash": "h1", "label": "chat"}
    store.append(item)
    store.append(item)  # 同作用域同 text_hash 不重复入索引
    assert store.exists("h1")
    assert len(store.iter_items()) == 1

    store.delete(["e1"])
    assert not store.exists("h1")
    assert store.iter_items() == []


def test_emb_index_dedup_is_scoped_by_task(store: VectorStore) -> None:
    """同文本可在不同 task 各存一份；同作用域内仍去重。"""
    base = {"text_hash": "h1", "label": "chat"}
    store.append({**base, "id": "a", "tenant": "default", "task": "general_chat"})
    store.append({**base, "id": "b", "tenant": "default", "task": "doc_qa"})
    store.append({**base, "id": "c", "tenant": "default", "task": "general_chat"})

    assert len(store.iter_items()) == 2
    assert store.get_by_hash("h1", tenant="default", task="doc_qa")["id"] == "b"
    assert store.get_by_hash("h1", tenant="default", task="general_chat")["id"] == "a"


def test_atomic_write_keeps_no_tmp(tmp_path, cfg: Config) -> None:
    store = VectorStore(tmp_path / "vector", cfg)
    store.load()
    store.upsert_task("general_chat", tenant="default", label_set=["chat"])
    leftovers = list((tmp_path / "vector").glob("*.tmp"))
    assert leftovers == []
