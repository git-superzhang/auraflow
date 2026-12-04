"""路由评测指标、稳定灰度选择和配置 diff（无外部依赖）。"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from typing import Any


def classification_metrics(rows: list[dict[str, Any]], elapsed_ms: list[int] | None = None) -> dict[str, Any]:
    total = len(rows)
    correct = sum(1 for row in rows if row["expected"] == row["actual"])
    labels = sorted({row["expected"] for row in rows} | {row["actual"] for row in rows})
    f1_by_label: dict[str, float] = {}
    for label in labels:
        tp = sum(1 for row in rows if row["expected"] == label and row["actual"] == label)
        fp = sum(1 for row in rows if row["expected"] != label and row["actual"] == label)
        fn = sum(1 for row in rows if row["expected"] == label and row["actual"] != label)
        denominator = 2 * tp + fp + fn
        f1_by_label[label] = (2 * tp / denominator) if denominator else 0.0
    macro_f1 = sum(f1_by_label.values()) / len(f1_by_label) if f1_by_label else 0.0
    search_rows = [row for row in rows if row["expected"] == "search"]
    missed_search = sum(1 for row in search_rows if row["actual"] != "search")
    false_search = sum(1 for row in rows if row["expected"] != "search" and row["actual"] == "search")
    latencies = sorted(elapsed_ms or [])

    def percentile(p: float) -> int:
        if not latencies:
            return 0
        index = min(len(latencies) - 1, max(0, int(round((len(latencies) - 1) * p))))
        return latencies[index]

    return {
        "total": total,
        "accuracy": correct / total if total else 0.0,
        "macro_f1": macro_f1,
        "f1_by_label": f1_by_label,
        "misroute_rate": 1 - (correct / total) if total else 0.0,
        "search_miss_rate": missed_search / len(search_rows) if search_rows else 0.0,
        "false_search_rate": false_search / total if total else 0.0,
        "p50_ms": percentile(0.50),
        "p95_ms": percentile(0.95),
    }


def rollout_bucket(task: str, input_text: str) -> int:
    digest = hashlib.sha256(f"{task}\0{input_text}".encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") % 100


def select_rollout_mode(rule: Any, task: str, input_text: str) -> str:
    """返回 stable / shadow / candidate；同一 task+input 永远落在同一桶。"""
    if rule is None or rule.mode == "stable":
        return "stable"
    if rule.mode == "shadow":
        return "shadow"
    if rule.mode == "percentage" and rollout_bucket(task, input_text) < max(0, min(100, rule.percentage)):
        return "candidate"
    return "stable"


def config_diff(before: dict[str, Any], after: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    changed: dict[str, Any] = {}
    for key in sorted(set(before) | set(after)):
        path = f"{prefix}.{key}" if prefix else key
        old = before.get(key, "<missing>")
        new = after.get(key, "<missing>")
        if isinstance(old, dict) and isinstance(new, dict):
            changed.update(config_diff(old, new, path))
        elif old != new:
            changed[path] = {"before": old, "after": new}
    return changed


_ROUTER_KEYS = {"fallback_enabled", "fallback_threshold", "fallback_timeout_s"}


def router_config_overrides(snapshot: Any) -> dict[str, Any]:
    """从版本快照提取路由策略覆盖；兼容 router 嵌套和顶层平铺两种写法。"""
    if not isinstance(snapshot, dict):
        return {}
    patch: dict[str, Any] = {}
    nested = snapshot.get("router")
    if isinstance(nested, dict):
        patch.update({key: nested[key] for key in _ROUTER_KEYS if key in nested})
        if "threshold" in nested and "fallback_threshold" not in patch:
            patch["fallback_threshold"] = nested["threshold"]
    for key in _ROUTER_KEYS:
        if key in snapshot:
            patch[key] = snapshot[key]
    if "threshold" in snapshot and "fallback_threshold" not in patch:
        patch["fallback_threshold"] = snapshot["threshold"]
    return patch


def model_anchor_override(snapshot: Any, role: str) -> tuple[bool, str]:
    """读取候选快照中的模型锚点；用 (found, value) 区分“未提供”和显式空值。"""
    if not isinstance(snapshot, dict):
        return False, ""
    model = snapshot.get("model")
    if not isinstance(model, dict) or role not in model:
        return False, ""
    binding = model[role]
    if isinstance(binding, str):
        return True, binding
    if isinstance(binding, dict) and "primary" in binding:
        value = binding["primary"]
        return True, "" if value is None else str(value)
    return False, ""


def deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """递归合并配置；只复制字典，不修改入参。"""
    merged = dict(base)
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def normalized_runtime_snapshot(snapshot: dict[str, Any], base: dict[str, Any]) -> dict[str, Any]:
    """把历史版本归一化为可校验的完整 RuntimeSettingsPayload 字典。

    完整快照直接以自身为准；只含 router/model 等片段时基于当前配置合并，
    避免应用一个阈值时意外清空搜索或其他模型锚点。
    """
    if not isinstance(snapshot, dict):
        raise ValueError("配置快照必须是 JSON object")
    # 始终递归补齐缺省字段；调用方显式提供的值优先，完整快照合并后保持不变。
    data = deep_merge(base, snapshot)
    router_patch = router_config_overrides(snapshot)
    if router_patch:
        router = dict(data.get("router") or {})
        router.update(router_patch)
        data["router"] = router
    return data
