#!/usr/bin/env python3
"""NumpyIndex 单 task 精确检索基准：环境、build、冷查询与稳态查询分位值。

用法：cd backend && python3 scripts/vector_query_benchmark.py [--check]
冷查询定义为每轮 build 后的第一次 query；不是进程/BLAS 尚未初始化的极端冷启动。
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.infra.vector_index import IndexItem, NumpyIndex  # noqa: E402

TENANT = "default"
TASK = "general_chat"


def _cpu_model() -> str:
    try:
        text = Path("/proc/cpuinfo").read_text(encoding="utf-8")
        match = re.search(r"^model name\s*:\s*(.+)$", text, re.MULTILINE)
        if match:
            return match.group(1).strip()
    except OSError:
        pass
    return platform.processor() or "unknown"


def _unit(rng: np.random.Generator, dim: int) -> np.ndarray:
    vec = rng.normal(size=dim).astype(np.float32)
    return vec / np.linalg.norm(vec)


def _stats(samples_ms: list[float]) -> dict[str, float | int]:
    values = np.asarray(samples_ms, dtype=np.float64)
    return {
        "count": int(values.size),
        "p50_ms": round(float(np.percentile(values, 50)), 4),
        "p95_ms": round(float(np.percentile(values, 95)), 4),
        "mean_ms": round(float(values.mean()), 4),
        "min_ms": round(float(values.min()), 4),
        "max_ms": round(float(values.max()), 4),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=10000)
    parser.add_argument("--dim", type=int, default=1024)
    parser.add_argument("--k", type=int, default=10)
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--warmup", type=int, default=10)
    parser.add_argument("--queries", type=int, default=40, help="每轮计时的稳态查询数")
    parser.add_argument("--seed", type=int, default=99)
    parser.add_argument(
        "--similarity",
        choices=("chunked", "full"),
        default="chunked",
        help="chunked 为当前实现；full 仅用于进程内复现优化前全量 GEMV",
    )
    parser.add_argument(
        "--check", action="store_true", help="稳态 p50 达到/超过 5ms 时以状态 1 退出"
    )
    args = parser.parse_args()
    if min(args.rows, args.dim, args.rounds, args.queries) <= 0 or args.warmup < 0:
        parser.error("rows/dim/rounds/queries 必须为正数，warmup 不能为负数")
    if args.similarity == "full":
        setattr(
            NumpyIndex,
            "_similarities",
            staticmethod(lambda task_mat, query_vec: task_mat @ query_vec),
        )

    rng = np.random.default_rng(args.seed)
    items = [
        IndexItem(
            id=f"x-{index}",
            task=TASK,
            label="chat",
            vector=_unit(rng, args.dim),
        )
        for index in range(args.rows)
    ]
    query_count = args.rounds * (args.warmup + args.queries + 1)
    queries = [_unit(rng, args.dim) for _ in range(max(query_count, 200))]

    build_samples: list[float] = []
    cold_samples: list[float] = []
    warm_samples: list[float] = []
    query_offset = 0
    for round_index in range(args.rounds):
        index = NumpyIndex(args.dim)
        started = time.perf_counter()
        index.build(items, {(TENANT, TASK): 0})
        build_samples.append((time.perf_counter() - started) * 1000)

        started = time.perf_counter()
        index.query(queries[query_offset], TENANT, TASK, args.k)
        cold_samples.append((time.perf_counter() - started) * 1000)
        query_offset += 1

        for _ in range(args.warmup):
            index.query(queries[query_offset], TENANT, TASK, args.k)
            query_offset += 1

        for _ in range(args.queries):
            query = queries[query_offset]
            query_offset += 1
            started = time.perf_counter()
            index.query(query, TENANT, TASK, args.k)
            warm_samples.append((time.perf_counter() - started) * 1000)

    report = {
        "environment": {
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "cpu": _cpu_model(),
            "logical_cpus": os.cpu_count(),
            "numpy": np.__version__,
            "openblas_num_threads": os.environ.get("OPENBLAS_NUM_THREADS", "unset"),
            "omp_num_threads": os.environ.get("OMP_NUM_THREADS", "unset"),
        },
        "dataset": {
            "rows_per_task": args.rows,
            "dim": args.dim,
            "k": args.k,
            "rounds": args.rounds,
            "warmup_queries_per_round": args.warmup,
            "timed_warm_queries_per_round": args.queries,
            "seed": args.seed,
            "similarity": args.similarity,
            "candidate_filter": (
                "precomputed contiguous matrix per (tenant, task); "
                "argpartition top-k; no per-query full-table mask/copy"
            ),
            "build_and_json_load_per_query": 0,
        },
        "build": _stats(build_samples),
        "first_query_after_build": _stats(cold_samples),
        "steady_state_query": _stats(warm_samples),
        "budget": {"steady_p50_max_exclusive_ms": 5.0, "n150_acceptance": "pending"},
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))

    failed = args.check and report["steady_state_query"]["p50_ms"] >= 5.0
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
