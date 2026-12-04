"""向量层本地存储：JSON 四文件为真相源 + registry/blacklist/override CRUD。
依赖：标准库 json/os；app.config（魔法数字）、app.db.base（时间戳）；不依赖数据库会话。
关系：被 vector_layer 读写；emb_index.json 供 VectorIndex 重建，ANN 文件仅由 VectorIndex 生成。
"""

from __future__ import annotations

import json
import logging
import math
import os
import statistics
import uuid
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import func, select

from app.config import Config
from app.db.base import utcnow_iso
from app.db.models import RouteLog
from app.db.session import get_session_factory

logger = logging.getLogger(__name__)


@dataclass
class TaskConfig:
    """单个 task 的注册信息与自适应阈值状态。"""

    tenant: str
    label_set: list[str]
    sim_th: float
    gap_th: float
    max_samples: int
    label_descriptions: dict[str, str] = field(default_factory=dict)
    fallback_label: str | None = None
    labels_version: int = 1
    params: dict[str, Any] = field(default_factory=dict)
    sim_window: list[float] = field(default_factory=list)
    gap_window: list[float] = field(default_factory=list)
    sample_count: int = 0
    enabled: bool = True
    last_recalc_at: str | None = None


@dataclass(frozen=True)
class BlacklistHit:
    """黑名单精确命中结果。"""

    label: str
    tenant: str
    task: str


def _clamp(value: float, lower: float, upper: float) -> float:
    """把自适应阈值限制在配置上下限内，避免极端方差导致永不命中/全命中。"""
    return max(lower, min(upper, value))


class VectorStore:
    """JSON 四文件读写与最小 CRUD；阈值校准/淘汰/route_log 在 P3/P4/P2 追加。"""

    def __init__(self, root: Path, cfg: Config) -> None:
        self.root = Path(root)
        self.cfg = cfg
        self.registry_path = self.root / "registry.json"
        self.emb_path = self.root / "emb_index.json"
        self.override_path = self.root / "override.json"
        self.blacklist_path = self.root / "blacklist.json"

        self._registry: dict[str, Any] = self._empty_registry()
        self._emb: list[dict[str, Any]] = []
        self._override: list[dict[str, Any]] = []
        self._blacklist: list[dict[str, Any]] = []
        self._blacklist_index: dict[tuple[str, str, str], dict[str, Any]] = {}
        # 去重键为 (tenant, task, text_hash)：同一作用域内才视为重复，跨 task 允许同文本各存一份
        self._hashes: set[tuple[str, str, str]] = set()
        self._tombstones: set[str] = set()

    # ---- 载入 ----

    def load(self) -> None:
        """从磁盘载入四文件；文件缺失时保持空结构（冷启动不做特殊兜底）。"""
        registry = self._read_json(self.registry_path, self._empty_registry())
        if not isinstance(registry, dict):
            raise ValueError(f"registry.json 结构非法: {self.registry_path}")
        registry.setdefault("version", 1)
        registry.setdefault("tasks", {})
        registry.setdefault("tombstones", [])
        registry.setdefault("params", {})
        registry.setdefault(
            "global_max_samples", self.cfg.get_int("vector.global_max_samples", 100000)
        )
        self._registry = registry
        for key, value in (registry.get("params") or {}).items():
            self.cfg.set_override(str(key), str(value))

        self._emb = list(self._read_json(self.emb_path, []))
        self._override = list(self._read_json(self.override_path, []))
        self._blacklist = list(self._read_json(self.blacklist_path, []))
        self._rebuild_blacklist_index()
        self._tombstones = {str(value) for value in self._registry.get("tombstones", [])}
        self._hashes = {
            key for item in self._emb if (key := self._hash_key(item)) is not None
        }

    @staticmethod
    def _hash_key(item: dict[str, Any]) -> tuple[str, str, str] | None:
        """样本去重键：同 (tenant, task) 内 text_hash 唯一；跨作用域允许同文本各存一份。"""
        text_hash = str(item.get("text_hash", ""))
        if not text_hash:
            return None
        return (
            str(item.get("tenant") or "default"),
            str(item.get("task", "")),
            text_hash,
        )

    # ---- registry ----

    def get_task(self, task: str) -> TaskConfig | None:
        raw = self._registry["tasks"].get(task)
        if raw is None:
            return None
        config = self._to_task_config(raw)
        config.sample_count = self._live_sample_count(task)
        return config

    def list_tasks(self) -> list[TaskConfig]:
        return [
            replace(
                self._to_task_config(raw),
                sample_count=self._live_sample_count(name),
            )
            for name, raw in sorted(self._registry["tasks"].items())
        ]

    def _live_sample_count(self, task: str) -> int:
        """按文件实际样本数统计（排除墓碑），避免依赖可能滞后的 registry 计数。"""
        return sum(
            1
            for item in self._emb
            if item.get("task") == task and item.get("status") != "tombstone"
        )

    def task_names(self) -> list[str]:
        """返回已注册 task 名称，供向量层重建索引时枚举命名空间。"""
        return sorted(self._registry["tasks"].keys())

    def window_stats(self, task: str) -> dict[str, Any]:
        """滑窗统计：均值/标准差/P50/P95 + 10 桶直方图，供租户行抽屉展示。"""
        raw = self._registry["tasks"].get(task) or {}
        sim_window = [float(value) for value in raw.get("sim_window", [])]
        gap_window = [float(value) for value in raw.get("gap_window", [])]

        def percentiles(values: list[float]) -> dict[str, float]:
            if not values:
                return {"mean": 0.0, "std": 0.0, "p50": 0.0, "p95": 0.0}
            ordered = sorted(values)
            return {
                "mean": round(statistics.fmean(ordered), 4),
                "std": round(statistics.pstdev(ordered), 4),
                "p50": ordered[len(ordered) // 2],
                "p95": ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))],
            }

        sim = percentiles(sim_window)
        gap = percentiles(gap_window)
        histogram: list[int] = [0] * 10
        for value in sim_window:
            index = min(9, max(0, int(value * 10)))
            histogram[index] += 1
        capacity = self.cfg.get_int("vector.window_size", 500)
        window_size = len(sim_window)
        return {
            "task": task,
            "window_size": window_size,
            "window_capacity": capacity,
            "cold": window_size < capacity,
            "sim": sim,
            "gap": gap,
            "histogram": histogram,
            "params": dict(raw.get("params") or {}),
            "last_recalc_at": raw.get("last_recalc_at"),
            "last_recalc_reason": raw.get("last_recalc_reason"),
        }

    # ---- 参数（全局 / task 覆盖） ----

    def param(self, key: str, task: str | None = None) -> Any:
        if task:
            raw = self._registry["tasks"].get(task)
            if raw is not None and key in (raw.get("params") or {}):
                return raw["params"][key]
        if key in (self._registry.get("params") or {}):
            return self._registry["params"][key]
        return self.cfg.get(key)

    def param_source(self, key: str, task: str | None = None) -> str:
        if task:
            raw = self._registry["tasks"].get(task)
            if raw is not None and key in (raw.get("params") or {}):
                return "task"
        if key in (self._registry.get("params") or {}):
            return "global"
        return "default"

    def param_keys(self) -> list[str]:
        return sorted(key for key in self.cfg.properties if key.startswith("vector."))

    def set_param(self, key: str, value: Any, task: str | None = None) -> Any:
        from app.infra.vector_params import coerce, spec_for, to_text

        spec = spec_for(key)
        if spec.readonly:
            raise ValueError(f"{key} 为只读参数")
        coerced = coerce(spec, value)
        text = to_text(coerced)
        if task:
            raw = self._registry["tasks"].get(task)
            if raw is None:
                raise KeyError(task)
            raw.setdefault("params", {})[key] = text
            if key == "vector.sim_th_default":
                raw["sim_th"] = float(text)
            elif key == "vector.gap_th_default":
                raw["gap_th"] = float(text)
        else:
            self._registry.setdefault("params", {})[key] = text
            self.cfg.set_override(key, text)
            # 命中判据立即同步到未单独覆盖的 task，保证配置页与租户表格一致
            for raw in self._registry["tasks"].values():
                if key in (raw.get("params") or {}):
                    continue
                if key == "vector.sim_th_default":
                    raw["sim_th"] = float(text)
                elif key == "vector.gap_th_default":
                    raw["gap_th"] = float(text)
        self._write_registry()
        return coerced

    def clear_param(self, key: str, task: str | None = None) -> None:
        if task:
            raw = self._registry["tasks"].get(task)
            if raw is not None:
                (raw.get("params") or {}).pop(key, None)
                if key == "vector.sim_th_default":
                    raw["sim_th"] = float(self.cfg.get_float("vector.sim_th_default", 0.82))
                elif key == "vector.gap_th_default":
                    raw["gap_th"] = float(self.cfg.get_float("vector.gap_th_default", 0.06))
        else:
            (self._registry.get("params") or {}).pop(key, None)
            self.cfg.clear_override(key)
        self._write_registry()

    def reset_thresholds(self, task: str | None = None) -> list[str]:
        """把指定 task（或全部）的阈值重置为全局默认，并清空滑窗。"""
        names = [task] if task else list(self._registry["tasks"])
        reset: list[str] = []
        for name in names:
            raw = self._registry["tasks"].get(name)
            if raw is None:
                continue
            raw["sim_th"] = self.cfg.get_float("vector.sim_th_default", 0.82)
            raw["gap_th"] = self.cfg.get_float("vector.gap_th_default", 0.06)
            raw["sim_window"] = []
            raw["gap_window"] = []
            raw["recalc_counter"] = 0
            raw["last_recalc_at"] = utcnow_iso()
            raw["last_recalc_reason"] = "manual_reset"
            raw.setdefault("params", {}).pop("vector.sim_th_default", None)
            raw["params"].pop("vector.gap_th_default", None)
            reset.append(name)
        if reset:
            self._write_registry()
        return reset


    def upsert_task(
        self,
        task: str,
        *,
        tenant: str,
        label_set: list[str],
        max_samples: int | None = None,
        label_descriptions: dict[str, str] | None = None,
    ) -> TaskConfig:
        tasks = self._registry["tasks"]
        raw = tasks.get(task)
        if raw is None:
            raw = {
                "tenant": tenant,
                "label_set": list(label_set),
                "label_descriptions": dict(label_descriptions or {}),
                "sim_th": self.cfg.get_float("vector.sim_th_default", 0.82),
                "gap_th": self.cfg.get_float("vector.gap_th_default", 0.06),
                "sim_window": [],
                "gap_window": [],
                "sample_count": 0,
                "max_samples": int(
                    max_samples or self.cfg.get_int("vector.max_samples_per_task", 20000)
                ),
                "enabled": True,
            }
            tasks[task] = raw
        else:
            raw["tenant"] = tenant
            raw["label_set"] = list(label_set)
            if label_descriptions is not None:
                raw["label_descriptions"] = dict(label_descriptions)
            if max_samples is not None:
                raw["max_samples"] = int(max_samples)
        self._write_registry()
        return self._to_task_config(raw)

    def set_enabled(self, task: str, enabled: bool) -> None:
        raw = self._registry["tasks"].get(task)
        if raw is None:
            raise KeyError(task)
        raw["enabled"] = bool(enabled)
        self._write_registry()

    # ---- 自适应阈值（docs/03-模块/向量层.md §6） ----

    def sim_th(self, task: str) -> float:
        raw = self._registry["tasks"].get(task) or {}
        return float(raw.get("sim_th", self.cfg.get_float("vector.sim_th_default", 0.82)))

    def gap_th(self, task: str) -> float:
        raw = self._registry["tasks"].get(task) or {}
        return float(raw.get("gap_th", self.cfg.get_float("vector.gap_th_default", 0.06)))

    def record_window(self, task: str, top: float, gap: float) -> None:
        """记录一次检索的 top/gap 到滑窗；仅在触发重算时落盘，避免每请求写文件。"""
        raw = self._registry["tasks"].get(task)
        if raw is None:
            return
        size = self.cfg.get_int("vector.window_size", 500)
        sim_window = list(raw.get("sim_window", []))[-size:]
        gap_window = list(raw.get("gap_window", []))[-size:]
        sim_window.append(float(top))
        gap_window.append(float(gap))
        raw["sim_window"] = sim_window[-size:]
        raw["gap_window"] = gap_window[-size:]
        raw["recalc_counter"] = int(raw.get("recalc_counter", 0)) + 1
        self._write_registry()  # 滑窗必须随 route_log 一起可观测，避免仅存内存
        self.maybe_recalibrate(task)

    def calibrate(self, task: str) -> tuple[float, float]:
        """均值 − 2σ 标定阈值并落盘；窗口不足时保持当前阈值。"""
        raw = self._registry["tasks"].get(task)
        if raw is None:
            return (
                self.cfg.get_float("vector.sim_th_default", 0.82),
                self.cfg.get_float("vector.gap_th_default", 0.06),
            )
        sim_window = raw.get("sim_window", [])
        gap_window = raw.get("gap_window", [])
        if len(sim_window) < self.cfg.get_int("vector.min_window", 100) or len(
            gap_window
        ) < self.cfg.get_int("vector.min_window", 100):
            return self.sim_th(task), self.gap_th(task)

        sim_mean = statistics.fmean(sim_window)
        gap_mean = statistics.fmean(gap_window)
        new_sim = _clamp(
            sim_mean - 2 * statistics.pstdev(sim_window),
            self.cfg.get_float("vector.sim_th_floor", 0.60),
            self.cfg.get_float("vector.sim_th_ceil", 0.95),
        )
        new_gap = _clamp(
            gap_mean - 2 * statistics.pstdev(gap_window),
            self.cfg.get_float("vector.gap_th_floor", 0.02),
            self.cfg.get_float("vector.gap_th_ceil", 0.30),
        )
        raw["sim_th"] = new_sim
        raw["gap_th"] = new_gap
        raw["last_sim_mean"] = sim_mean
        raw["last_gap_mean"] = gap_mean
        raw["last_recalc_at"] = utcnow_iso()
        raw["recalc_counter"] = 0
        self._write_registry()
        logger.info(
            "vector_threshold_recalibrated",
            extra={
                "event": "vector_threshold_recalibrated",
                "task": task,
                "sim_th": round(new_sim, 4),
                "gap_th": round(new_gap, 4),
                "sim_mean": round(sim_mean, 4),
                "gap_mean": round(gap_mean, 4),
                "window": len(sim_window),
            },
        )
        return new_sim, new_gap

    def maybe_recalibrate(self, task: str, *, force: bool = False) -> bool:
        """三个重算时机：每 N 条样本 / 均值漂移超阈值 / 人工确认强制。"""
        raw = self._registry["tasks"].get(task)
        if raw is None:
            return False
        sim_window = raw.get("sim_window", [])
        if len(sim_window) < self.cfg.get_int("vector.min_window", 100):
            return False

        counter = int(raw.get("recalc_counter", 0))
        due_count = counter >= self.cfg.get_int("vector.recalc_every", 50)
        sim_mean = statistics.fmean(sim_window)
        last_mean = raw.get("last_sim_mean")
        drifted = last_mean is not None and abs(
            sim_mean - float(last_mean)
        ) > self.cfg.get_float("vector.drift_delta", 0.05)
        if not (force or due_count or drifted):
            return False
        raw["last_recalc_reason"] = (
            "manual" if force else "drift" if drifted else "recalc_every"
        )
        self.calibrate(task)
        return True

    # ---- 黑名单 ----

    def blacklist_get(self, normalized: str, *, tenant: str, task: str) -> BlacklistHit | None:
        entry = self._blacklist_index.get((tenant, task, normalized))
        if entry is None:
            return None
        return BlacklistHit(label=str(entry["label"]), tenant=tenant, task=task)

    def blacklist_upsert(self, *, tenant: str, task: str, normalized: str, label: str) -> None:
        key = (tenant, task, normalized)
        entry = self._blacklist_index.get(key)
        if entry is None:
            entry = {"tenant": tenant, "task": task, "normalized": normalized, "label": label}
            self._blacklist.append(entry)
            self._blacklist_index[key] = entry
        else:
            entry["label"] = label
        self._write_blacklist()

    def blacklist_delete(self, *, tenant: str, task: str, normalized: str) -> None:
        key = (tenant, task, normalized)
        if self._blacklist_index.pop(key, None) is None:
            return
        self._blacklist = [
            entry
            for entry in self._blacklist
            if (entry["tenant"], entry["task"], entry["normalized"]) != key
        ]
        self._write_blacklist()

    def blacklist_list(self) -> list[dict[str, Any]]:
        return [dict(entry) for entry in self._blacklist]

    # ---- emb_index（真相源） ----

    def exists(self, text_hash: str) -> bool:
        """全局判断文本是否已入库（不区分作用域，仅诊断/测试用）。"""
        return any(key[2] == text_hash for key in self._hashes)

    def append(self, item: dict[str, Any], *, status: str = "active") -> None:
        key = self._hash_key(item)
        if key is not None and (key in self._hashes or key[2] in self._tombstones):
            return  # 同作用域同文本/已永久删除的文本不再入索引
        record = dict(item)
        record.setdefault("status", status)
        record.setdefault("protected", False)
        record.setdefault("source", "auto")
        record.setdefault("hit_count", 0)
        record.setdefault("last_hit_at", None)
        record.setdefault("created_at", utcnow_iso())
        record.setdefault("active_days", 0)
        record.setdefault("consistency", 1.0)
        record.setdefault("confirmations", 0)
        record.setdefault("recheck_attempts", 0)
        record.setdefault("supersedes", [])
        record.setdefault("quarantine_reason", None)
        record.setdefault("weight", 1.0)
        self._emb.append(record)
        if key is not None:
            self._hashes.add(key)
        self._write_emb()

    def delete(self, ids: list[str]) -> None:
        drop = set(ids)
        if not drop:
            return
        kept: list[dict[str, Any]] = []
        for item in self._emb:
            if item.get("id") in drop:
                key = self._hash_key(item)
                if key is not None:
                    self._hashes.discard(key)
                continue
            kept.append(item)
        self._emb = kept
        self._write_emb()

    def iter_items(self, *, task: str | None = None) -> list[dict[str, Any]]:
        if task is None:
            return list(self._emb)
        return [item for item in self._emb if item.get("task") == task]

    def clear_embeddings(self) -> int:
        """清空 emb_index.json 与文本哈希去重表；返回清空前的样本数。"""
        count = len(self._emb)
        self._emb = []
        self._hashes = set()
        self._write_emb()
        return count

    def bump_hit(self, ids: list[str]) -> None:
        """命中计数只改内存，随下一次落盘（回写/淘汰）持久化，避免每请求写大文件。"""
        target = set(ids)
        now = utcnow_iso()
        for item in self._emb:
            if item.get("id") in target:
                item["hit_count"] = int(item.get("hit_count", 0) or 0) + 1
                item["last_hit_at"] = now
                item["active_days"] = self._age_days(item)

    # ---- 静默信任 + 自动质检（docs 变更） ----

    def is_tombstoned(self, text_hash: str) -> bool:
        return text_hash in self._tombstones

    def get_by_hash(
        self, text_hash: str, *, tenant: str | None = None, task: str | None = None
    ) -> dict[str, Any] | None:
        """按 text_hash 查找；传 tenant/task 时只在对应作用域内查找（回写去重用）。"""

        def in_scope(item: dict[str, Any]) -> bool:
            if item.get("text_hash") != text_hash:
                return False
            if tenant is not None and str(item.get("tenant") or "default") != tenant:
                return False
            if task is not None and str(item.get("task", "")) != task:
                return False
            return True

        matches = [item for item in self._emb if in_scope(item)]
        # override 样本（含手动新增）同样参与去重，避免同文本重复回写
        emb_ids = {item.get("id") for item in matches}
        matches += [
            item
            for item in self._override
            if in_scope(item) and item.get("id") not in emb_ids
        ]
        for item in matches:
            if item.get("status") == "active":
                return dict(item)
        return dict(matches[0]) if matches else None

    def quarantine(
        self, sample_id: str, reason: str, suggested_label: str | None = None
    ) -> dict[str, Any] | None:
        """移出命中候选但保留文件可回溯；不自动删除。同 id 的 emb/override 双份同步。"""
        targets = self._find_all(sample_id)
        if not targets:
            return None
        for target in targets:
            target["status"] = "quarantined"
            target["quarantine_reason"] = reason
            target["quarantined_at"] = utcnow_iso()
            if suggested_label:
                target["suggested_label"] = suggested_label
        self._write_emb()
        self._write_override()
        return dict(targets[0])

    def restore(self, sample_id: str, label: str | None = None) -> dict[str, Any] | None:
        targets = self._find_all(sample_id)
        if not targets or all(t.get("status") == "tombstone" for t in targets):
            return None
        for target in targets:
            if target.get("status") == "tombstone":
                continue
            if label:
                target["label"] = label
            target["status"] = "active"
            target["quarantine_reason"] = None
            target["suggested_label"] = None
        self._write_emb()
        self._write_override()
        return dict(targets[0])

    def tombstone(self, sample_id: str) -> dict[str, Any] | None:
        """人工永久删除：text_hash 拉黑，后续同文本回写一律拦截。"""
        targets = self._find_all(sample_id)
        if not targets:
            return None
        for target in targets:
            target["status"] = "tombstone"
            target["quarantine_reason"] = "manual_tombstone"
        text_hash = str(targets[0].get("text_hash", ""))
        if text_hash:
            self._tombstones.add(text_hash)
            self._registry["tombstones"] = sorted(self._tombstones)
            self._write_registry()
        self._write_emb()
        self._write_override()
        return dict(targets[0])

    def supersede(self, old_id: str, new_label: str, source: str) -> dict[str, Any] | None:
        """同文本不同标签：新样本生效，旧样本保留历史但不拉黑文本。"""
        old = self._find(old_id)
        if old is None:
            return None
        old["status"] = "tombstone"
        old["quarantine_reason"] = f"superseded_by:{new_label}"
        record = dict(old)
        record["id"] = uuid.uuid4().hex
        record["label"] = new_label
        record["source"] = source
        record["status"] = "active"
        record["quarantine_reason"] = None
        record["protected"] = source in {"override", "generative_override"}
        record["supersedes"] = [old_id, *list(old.get("supersedes") or [])]
        record["created_at"] = utcnow_iso()
        record["hit_count"] = 0
        record["last_hit_at"] = None
        record["active_days"] = 0
        record["consistency"] = 1.0
        record["confirmations"] = 0
        record["recheck_attempts"] = 0
        self._emb.append(record)
        self._write_emb()
        return dict(record)

    def bump_confirmations(self, sample_id: str) -> dict[str, Any] | None:
        """复核一致：累计确认次数并更新一致率。"""
        target = self._find(sample_id)
        if target is None:
            return None
        target["confirmations"] = int(target.get("confirmations", 0) or 0) + 1
        target["recheck_attempts"] = int(target.get("recheck_attempts", 0) or 0) + 1
        target["consistency"] = self._consistency(target)
        self._write_emb()
        return dict(target)

    def record_mismatch(self, sample_id: str) -> dict[str, Any] | None:
        """复核不一致：只降低一致率，隔离由调用方决定。"""
        target = self._find(sample_id)
        if target is None:
            return None
        target["recheck_attempts"] = int(target.get("recheck_attempts", 0) or 0) + 1
        target["consistency"] = self._consistency(target)
        self._write_emb()
        return dict(target)

    def promote(self, sample_id: str) -> dict[str, Any] | None:
        """复核通过达到阈值：升级 protected，并写入 override 长期保留。"""
        target = self._find(sample_id)
        if target is None:
            return None
        target["protected"] = True
        target["source"] = "override"
        self._write_emb()
        if not any(entry.get("id") == sample_id for entry in self._override):
            record = dict(target)
            record["protected"] = True
            record["source"] = "override"
            self._override.append(record)
            self._write_override()
        task = str(target.get("task", ""))
        if task:
            self.maybe_recalibrate(task, force=True)
        return dict(target)

    def list_quarantined(self, task: str) -> list[dict[str, Any]]:
        seen_ids: set[str] = set()
        rows = []
        for item in self._emb:
            if item.get("task") == task and item.get("status") == "quarantined":
                rows.append(dict(item))
            if item.get("id"):
                seen_ids.add(str(item["id"]))
        # 手动 override 样本只在 override.json，同样需要出现在隔离队列
        for item in self._override:
            if str(item.get("id", "")) in seen_ids:
                continue
            if item.get("task") == task and item.get("status") == "quarantined":
                rows.append(dict(item))
        return rows

    def list_samples(
        self,
        *,
        task: str | None = None,
        status: str | None = None,
        source: str | None = None,
        protected: bool | None = None,
        observing: bool | None = None,
        q: str | None = None,
    ) -> list[dict[str, Any]]:
        observe_days = int(self.cfg.get_int("vector.observe_days", 7))
        keyword = (q or "").strip().lower()
        rows: list[dict[str, Any]] = []

        def keep(item: dict[str, Any]) -> bool:
            if task and item.get("task") != task:
                return False
            if status:
                if item.get("status") != status:
                    return False
            elif item.get("status") == "tombstone":
                # 默认不展示墓碑，显式传 status=tombstone 才可查
                return False
            if source and item.get("source") != source:
                return False
            if protected is not None and bool(item.get("protected")) is not protected:
                return False
            if observing is not None:
                is_observing = (
                    item.get("status") == "active"
                    and int(item.get("active_days", 0) or 0) < observe_days
                )
                if is_observing is not observing:
                    return False
            if keyword and keyword not in str(item.get("text", "")).lower():
                return False
            return True

        seen_ids: set[str] = set()
        for item in reversed(self._emb):
            if keep(item):
                rows.append(dict(item))
            if item.get("id"):
                seen_ids.add(str(item["id"]))
        # 手动新增的 override 样本只存在于 override.json，合并进列表（同 id 去重）
        for item in reversed(self._override):
            if str(item.get("id", "")) in seen_ids:
                continue
            if keep(item):
                rows.append(dict(item))
        return rows

    def tombstone_batch(self, task: str, pattern: str) -> list[str]:
        """按 精确文本 / 前缀* / * 批量永久删除。"""
        match = pattern.strip()
        removed: list[str] = []
        emb_ids = {str(item.get("id", "")) for item in self._emb}
        candidates = list(self._emb) + [
            item for item in self._override if str(item.get("id", "")) not in emb_ids
        ]
        for item in candidates:
            if item.get("task") != task or item.get("status") == "tombstone":
                continue
            text = str(item.get("text", ""))
            hit = (
                match == "*"
                or (match.endswith("*") and text.startswith(match[:-1]))
                or text == match
            )
            if hit and self.tombstone(str(item["id"])) is not None:
                removed.append(str(item["id"]))
        return removed

    def suggested_label(self, sample_id: str) -> str | None:
        target = self._find(sample_id)
        return str(target.get("suggested_label")) if target and target.get("suggested_label") else None

    def consistency_of(self, sample_id: str) -> float:
        target = self._find(sample_id)
        return self._consistency(target) if target is not None else 0.0

    @staticmethod
    def _consistency(item: dict[str, Any]) -> float:
        attempts = int(item.get("recheck_attempts", 0) or 0)
        if attempts <= 0:
            return float(item.get("consistency", 1.0) or 0.0)
        return int(item.get("confirmations", 0) or 0) / attempts

    def _find(self, sample_id: str) -> dict[str, Any] | None:
        matches = self._find_all(sample_id)
        return matches[0] if matches else None

    def _find_all(self, sample_id: str) -> list[dict[str, Any]]:
        """同 id 可能同时存在于 emb_index.json 与 override.json（promote 双份）。"""
        matches = [item for item in self._emb if item.get("id") == sample_id]
        matches += [item for item in self._override if item.get("id") == sample_id]
        return matches

    @staticmethod
    def _age_days(item: dict[str, Any]) -> int:
        created = str(item.get("created_at", ""))
        if not created:
            return 0
        try:
            created_at = datetime.strptime(created, "%Y-%m-%dT%H:%M:%SZ").replace(
                tzinfo=timezone.utc
            )
        except ValueError:
            return 0
        return max(0, (datetime.now(timezone.utc) - created_at).days)

    # ---- 淘汰（docs/03-模块/向量层.md §8） ----

    def value(self, item: dict[str, Any], now: datetime | None = None) -> float:
        """价值 = 命中次数 × 近期衰减；protected 视为无穷大。"""
        if item.get("protected"):
            return float("inf")
        hits = int(item.get("hit_count", 0) or 0)
        last_hit = item.get("last_hit_at")
        if hits <= 0 or not last_hit:
            return 0.0
        try:
            hit_at = datetime.strptime(str(last_hit), "%Y-%m-%dT%H:%M:%SZ").replace(
                tzinfo=timezone.utc
            )
        except ValueError:
            return 0.0
        current = now or datetime.now(timezone.utc)
        days = max(0.0, (current - hit_at).total_seconds() / 86400.0)
        half_life = float(self.param("vector.half_life_days", str(item.get("task", ""))) or 7)
        lam = math.log(2) / half_life if half_life > 0 else 0.0
        weight = float(item.get("weight", 1.0) or 1.0)
        return hits * weight * math.exp(-lam * days)

    def prune(self, task: str) -> list[str]:
        """先按单 task 上限、再按全局上限淘汰；protected/tombstone 不淘汰，隔离样本优先。"""
        if not self.cfg.get_bool("vector.prune_enabled", True):
            return []
        raw = self._registry["tasks"].get(task)
        if raw is None:
            return []
        evicted: list[str] = []

        task_items = [
            item
            for item in self._emb
            if item.get("task") == task and item.get("status") != "tombstone"
        ]
        max_samples = int(
            raw.get("max_samples", self.cfg.get_int("vector.max_samples_per_task", 20000))
        )
        if len(task_items) > max_samples:
            evicted.extend(self._pick(task_items, len(task_items) - max_samples))

        dropped = set(evicted)
        remaining = [
            item
            for item in self._emb
            if item.get("id") not in dropped and item.get("status") != "tombstone"
        ]
        global_max = int(
            self._registry.get("global_max_samples")
            or self.cfg.get_int("vector.global_max_samples", 100000)
        )
        if len(remaining) > global_max:
            evicted.extend(self._pick(remaining, len(remaining) - global_max))

        if not evicted:
            return []
        self.delete(evicted)
        for name, task_raw in self._registry["tasks"].items():
            task_raw["sample_count"] = sum(1 for item in self._emb if item.get("task") == name)
        self._write_registry()
        logger.info(
            "vector_pruned",
            extra={"event": "vector_pruned", "task": task, "evicted": len(evicted)},
        )
        return evicted

    def _pick(self, items: list[dict[str, Any]], need: int) -> list[str]:
        """按「隔离样本优先 → 价值升序 → 创建时间升序」淘汰，protected/tombstone 不参与。"""
        if need <= 0:
            return []
        now = datetime.now(timezone.utc)
        candidates = [
            item
            for item in items
            if not item.get("protected") and item.get("status") != "tombstone"
        ]
        candidates.sort(
            key=lambda item: (
                item.get("status") != "quarantined",
                self.value(item, now),
                str(item.get("created_at", "")),
            )
        )
        return [str(item["id"]) for item in candidates[:need]]

    # ---- override（最高优先级） ----

    def clear_overrides(self) -> int:
        """清空 override.json；返回清空前的条数。"""
        count = len(self._override)
        self._override = []
        self._write_override()
        return count

    def append_override(self, item: dict[str, Any]) -> dict[str, Any]:
        record = dict(item)
        record["protected"] = True
        record["source"] = "override"
        record.setdefault("status", "active")
        record.setdefault("active_days", 0)
        record.setdefault("consistency", 1.0)
        record.setdefault("confirmations", 0)
        record.setdefault("supersedes", [])
        record.setdefault("quarantine_reason", None)
        record.setdefault("weight", 1.0)
        record.setdefault("created_at", utcnow_iso())
        self._override.append(record)
        self._write_override()
        return record

    # ---- route_log（SQLite，docs/03-模块/向量层.md §3.6） ----

    async def record_route(self, entry: dict[str, Any]) -> None:
        record = RouteLog(
            id=str(entry.get("id") or uuid.uuid4().hex),
            ts=str(entry.get("ts") or utcnow_iso()),
            tenant=str(entry.get("tenant") or self._tenant_of(str(entry.get("task", "")))),
            task=str(entry.get("task", "")),
            text_hash=str(entry.get("text_hash", "")),
            text=str(entry.get("text", "")),
            stage=str(entry.get("stage", "")),
            intent=str(entry.get("intent", "")),
            confidence=float(entry.get("confidence") or 0.0),
            top_sim=float(entry.get("top_sim") or 0.0),
            gap=float(entry.get("gap") or 0.0),
            sim_th=float(entry.get("sim_th") or 0.0),
            gap_th=float(entry.get("gap_th") or 0.0),
            d1router_gap=float(entry.get("d1router_gap") or 0.0),
            hit=bool(entry.get("hit", False)),
            writeback=bool(entry.get("writeback", False)),
            writeback_reason=str(entry.get("writeback_reason", "")),
            candidate_count=int(entry.get("candidate_count") or 0),
            elapsed_ms=int(entry.get("elapsed_ms") or 0),
            source=str(entry.get("source", "")),
            probabilities=json.dumps(entry.get("probabilities") or {}, ensure_ascii=False),
            trace=json.dumps(entry.get("trace") or [], ensure_ascii=False),
            vector_error=str(entry.get("vector_error", "") or ""),
            api_key_id=entry.get("api_key_id"),
            request_id=entry.get("request_id"),
            tokens=int(entry.get("tokens") or 0),
            decision_fallback=bool(entry.get("decision_fallback", False)),
            default_chat_fallback=bool(entry.get("default_chat_fallback", False)),
        )
        async with get_session_factory()() as session:
            session.add(record)
            await session.commit()

    async def query_routes(
        self,
        *,
        tenant: str | None = None,
        task: str | None = None,
        stage: str | None = None,
        since: str | None = None,
        hit: bool | None = None,
        q: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        conditions = []
        if tenant:
            conditions.append(RouteLog.tenant == tenant)
        if task:
            conditions.append(RouteLog.task == task)
        if stage:
            conditions.append(RouteLog.stage == stage)
        if since:
            conditions.append(RouteLog.ts >= since)
        if hit is not None:
            conditions.append(RouteLog.hit == hit)
        if q:
            conditions.append(RouteLog.text.contains(q))

        statement = select(RouteLog)
        count_statement = select(func.count()).select_from(RouteLog)
        if conditions:
            statement = statement.where(*conditions)
            count_statement = count_statement.where(*conditions)
        statement = statement.order_by(RouteLog.ts.desc()).limit(limit).offset(offset)

        async with get_session_factory()() as session:
            rows = list((await session.execute(statement)).scalars())
            total = int((await session.execute(count_statement)).scalar_one())
        return [self._route_row(row) for row in rows], total

    def _tenant_of(self, task: str) -> str:
        raw = self._registry["tasks"].get(task) or {}
        return str(raw.get("tenant", "default"))

    @staticmethod
    def _route_row(row: RouteLog) -> dict[str, Any]:
        return {
            "id": row.id,
            "ts": row.ts,
            "tenant": row.tenant,
            "task": row.task,
            "text_hash": row.text_hash,
            "text": row.text,
            "stage": row.stage,
            "intent": row.intent,
            "confidence": row.confidence,
            "top_sim": row.top_sim,
            "gap": row.gap,
            "sim_th": row.sim_th,
            "gap_th": row.gap_th,
            "d1router_gap": row.d1router_gap,
            "hit": row.hit,
            "writeback": row.writeback,
            "writeback_reason": row.writeback_reason,
            "candidate_count": row.candidate_count,
            "elapsed_ms": row.elapsed_ms,
            "source": row.source,
            "probabilities": json.loads(row.probabilities or "{}"),
            "trace": json.loads(row.trace or "[]"),
            "feedback": row.feedback,
            "correct_label": row.correct_label,
            "feedback_at": row.feedback_at,
            "vector_error": row.vector_error,
            "decision_fallback": bool(getattr(row, "decision_fallback", False)),
            "default_chat_fallback": bool(getattr(row, "default_chat_fallback", False)),
            "api_key_id": row.api_key_id,
            "request_id": row.request_id,
            "tokens": row.tokens,
        }

    def list_overrides(self, task: str) -> list[dict[str, Any]]:
        return [dict(item) for item in self._override if item.get("task") == task]

    async def get_route(self, route_id: str) -> dict[str, Any] | None:
        async with get_session_factory()() as session:
            row = await session.get(RouteLog, route_id)
        return self._route_row(row) if row is not None else None

    async def fetch_routes_between(
        self, start: str, end: str, *, task: str | None = None
    ) -> list[dict[str, Any]]:
        """取时间窗内监控所需的最小列；读时聚合，不建预聚合表。"""
        conditions = [RouteLog.ts >= start, RouteLog.ts <= end]
        if task:
            conditions.append(RouteLog.task == task)
        statement = select(
            RouteLog.ts,
            RouteLog.hit,
            RouteLog.stage,
            RouteLog.elapsed_ms,
            RouteLog.writeback,
            RouteLog.feedback,
            RouteLog.vector_error,
        ).where(*conditions)
        async with get_session_factory()() as session:
            rows = (await session.execute(statement)).all()
        return [
            {
                "ts": row.ts,
                "hit": row.hit,
                "stage": row.stage,
                "elapsed_ms": row.elapsed_ms,
                "writeback": row.writeback,
                "feedback": row.feedback,
                "vector_error": row.vector_error,
            }
            for row in rows
        ]

    async def set_route_feedback(
        self, route_id: str, feedback: str | None, correct_label: str | None
    ) -> dict[str, Any] | None:
        """写入/撤销人工纠错标记；feedback 为空表示撤销。"""
        async with get_session_factory()() as session:
            row = await session.get(RouteLog, route_id)
            if row is None:
                return None
            row.feedback = feedback
            row.correct_label = correct_label if feedback else None
            row.feedback_at = utcnow_iso() if feedback else None
            await session.commit()
            await session.refresh(row)
            return self._route_row(row)

    # ---- 内部 ----

    def _empty_registry(self) -> dict[str, Any]:
        return {
            "version": 1,
            "tasks": {},
            "global_max_samples": self.cfg.get_int("vector.global_max_samples", 100000),
        }

    def _to_task_config(self, raw: dict[str, Any]) -> TaskConfig:
        return TaskConfig(
            tenant=str(raw.get("tenant", "default")),
            label_set=list(raw.get("label_set", [])),
            label_descriptions=dict(raw.get("label_descriptions", {})),
            params=dict(raw.get("params", {})),
            sim_th=float(raw.get("sim_th", self.cfg.get_float("vector.sim_th_default", 0.82))),
            gap_th=float(raw.get("gap_th", self.cfg.get_float("vector.gap_th_default", 0.06))),
            sim_window=list(raw.get("sim_window", [])),
            gap_window=list(raw.get("gap_window", [])),
            sample_count=int(raw.get("sample_count", 0)),
            max_samples=int(
                raw.get("max_samples", self.cfg.get_int("vector.max_samples_per_task", 20000))
            ),
            enabled=bool(raw.get("enabled", True)),
            last_recalc_at=raw.get("last_recalc_at"),
        )

    def _read_json(self, path: Path, default: Any) -> Any:
        if not path.is_file():
            return default
        raw = path.read_text(encoding="utf-8").strip()
        if not raw:
            return default
        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError(f"JSON 文件损坏: {path}") from exc

    def _atomic_write(self, path: Path, data: Any) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)  # 先写临时文件再原子替换，避免半截文件破坏真相源

    def _write_registry(self) -> None:
        self._atomic_write(self.registry_path, self._registry)

    def _write_emb(self) -> None:
        self._atomic_write(self.emb_path, self._emb)

    def _write_override(self) -> None:
        self._atomic_write(self.override_path, self._override)

    def _write_blacklist(self) -> None:
        self._atomic_write(self.blacklist_path, self._blacklist)

    def _rebuild_blacklist_index(self) -> None:
        self._blacklist_index = {
            (str(entry["tenant"]), str(entry["task"]), str(entry["normalized"])): entry
            for entry in self._blacklist
        }
