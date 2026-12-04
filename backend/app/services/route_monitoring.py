"""路由健康统计的纯聚合逻辑，从 vector_admin 路由层提取。

输入为已从 SQLite/JSON 样本读出的字典，不持有 Session，便于测试和复用。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any


def summarize_route_stats(rows: list[dict[str, Any]], items: list[dict[str, Any]]) -> dict[str, Any]:
    hits = [row for row in rows if row.get("hit")]
    elapsed = sorted(int(row.get("elapsed_ms", 0)) for row in hits)
    p50 = elapsed[len(elapsed) // 2] if elapsed else 0

    sources: dict[str, int] = {}
    for item in items:
        if item.get("status") == "active":
            key = str(item.get("source", "auto"))
            sources[key] = sources.get(key, 0) + 1

    trend: dict[str, dict[str, int]] = {}
    for row in rows:
        day = str(row.get("ts", ""))[:10]
        bucket = trend.setdefault(day, {"vector": 0, "d1router": 0})
        bucket["vector" if row.get("hit") else "d1router"] += 1

    cutoff = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
    recent = [
        item
        for item in items
        if item.get("status") == "quarantined"
        and str(item.get("quarantined_at") or "") >= cutoff
    ]
    decision_fallbacks = sum(1 for row in rows if row.get("decision_fallback"))
    default_chat_fallbacks = sum(1 for row in rows if row.get("default_chat_fallback"))

    return {
        "hit_rate": len(hits) / len(rows) if rows else 0.0,
        "decision_fallback_total": decision_fallbacks,
        "decision_fallback_rate": decision_fallbacks / len(rows) if rows else 0.0,
        "default_chat_fallback_total": default_chat_fallbacks,
        "default_chat_fallback_rate": default_chat_fallbacks / len(rows) if rows else 0.0,
        "hit_p50_ms": p50,
        # 保留既有开发机经验参考值；它不是 N150 性能承诺。
        "saved_ms_vs_d1router": max(0, 1572 - p50),
        "quarantine_pending": sum(1 for item in items if item.get("status") == "quarantined"),
        "total_samples": len(items),
        "active": sum(1 for item in items if item.get("status") == "active"),
        "quarantined": sum(1 for item in items if item.get("status") == "quarantined"),
        "tombstone": sum(1 for item in items if item.get("status") == "tombstone"),
        "source_counts": sources,
        "trend": trend,
        "quarantine_recent": len(recent),
        "auto_promoted": sum(
            1 for item in items if int(item.get("confirmations", 0) or 0) >= 2
        ),
    }
