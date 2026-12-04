"""20 条样本向量层冒烟：命中延迟 / label 一致率 / 未命中降级率。
依赖：numpy（必需）、hnswlib（可选）；不启动 FastAPI、不调用 Ollama/d1router。
关系：直接驱动 VectorLayer，验证「注册→建索引→命中→降级」整条旁路可用。
用法：cd backend && python3 scripts/vector_smoke.py [--backend numpy|hnswlib]
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import get_config  # noqa: E402
from app.infra.vector_index import create_index  # noqa: E402
from app.infra.vector_layer import VectorLayer  # noqa: E402
from app.infra.vector_store import VectorStore  # noqa: E402

DIM = 768
TASK = "general_chat"

SAMPLES: list[tuple[str, str]] = [
    ("写一个快速排序", "code"),
    ("帮我实现二分查找", "code"),
    ("解释这段 Python 代码", "code"),
    ("把这句话翻译成英文", "translate"),
    ("翻译成日文", "translate"),
    ("这段英文什么意思", "translate"),
    ("润色一下我的邮件", "rewrite"),
    ("改写得更正式一些", "rewrite"),
    ("把这段话精简一点", "rewrite"),
    ("总结这篇文章", "summarize"),
    ("提炼下面的要点", "summarize"),
    ("用三句话概括", "summarize"),
    ("1+1 等于几", "math"),
    ("计算一下复利", "math"),
    ("解这个方程", "math"),
    ("分析这个逻辑题", "logic"),
    ("这个推理有什么漏洞", "logic"),
    ("帮我论证这个观点", "logic"),
    ("今天有什么新闻", "search"),
    ("查一下最新汇率", "search"),
]

MISSES = [
    "你好呀",
    "随便聊聊",
    "在吗",
    "今天心情不错",
    "讲个笑话",
    "你叫什么名字",
    "推荐一部电影",
    "周末去哪玩",
    "如何学习游泳",
    "帮我订一张机票",
    "附近有什么好吃的",
    "这首歌叫什么",
    "明天会下雨吗",
    "怎么养一只猫",
    "推荐几本书",
    "如何提高睡眠质量",
    "怎么练习写作",
    "有什么好的健身计划",
    "如何管理时间",
    "聊聊人工智能的未来",
]


class HashEmbedder:
    """确定性向量化：同文本同向量，便于离线冒烟而不依赖 Ollama。"""

    async def embed(self, texts: list[str], *, model: str | None = None) -> list[np.ndarray]:
        vectors: list[np.ndarray] = []
        for text in texts:
            seed = int.from_bytes(hashlib.sha256(text.encode("utf-8")).digest()[:8], "big")
            vec = np.random.default_rng(seed).normal(size=DIM).astype(np.float32)
            vectors.append(vec / np.linalg.norm(vec))
        return vectors

    async def embed_query(self, text: str, *, model: str | None = None) -> np.ndarray:
        return (await self.embed([text], model=model))[0]

    async def embed_sample(self, text: str, *, model: str | None = None) -> np.ndarray:
        return (await self.embed([text], model=model))[0]


def _text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


async def _run(backend: str) -> int:
    cfg = get_config()
    embedder = HashEmbedder()

    with tempfile.TemporaryDirectory() as tmp:
        store = VectorStore(Path(tmp), cfg)
        store.load()
        store.upsert_task(
            TASK, tenant="default", label_set=sorted({label for _, label in SAMPLES})
        )

        vectors = await embedder.embed([text for text, _ in SAMPLES])
        for index, ((text, label), vector) in enumerate(zip(SAMPLES, vectors)):
            store.append(
                {
                    "id": f"seed-{index}",
                    "task": TASK,
                    "text": text,
                    "text_hash": _text_hash(text),
                    "label": label,
                    "vector": vector.tolist(),
                    "status": "active",
                }
            )

        index_impl = create_index(
            backend,
            DIM,
            m=cfg.get_int("vector.hnsw.m", 16),
            ef=cfg.get_int("vector.hnsw.ef", 100),
            ef_construction=cfg.get_int("vector.hnsw.ef_construction", 200),
        )
        layer = VectorLayer(embedder, store, index_impl, cfg)
        await layer.ensure_index()

        latencies: list[float] = []
        correct = 0
        total = 0
        for _ in range(5):
            for text, label in SAMPLES:
                started = time.perf_counter()
                hit = await layer.route(text, TASK)
                latencies.append((time.perf_counter() - started) * 1000)
                total += 1
                correct += int(hit is not None and hit.label == label)

        degraded = 0
        for text in MISSES:
            degraded += int(await layer.route(text, TASK) is None)

    p50 = float(np.percentile(latencies, 50))
    agreement = correct / total
    print(f"backend={type(index_impl).__name__}")
    print(f"命中样本: {correct}/{total}  label 一致率={agreement:.2%}  p50={p50:.2f}ms")
    print(f"未命中样本: {degraded}/{len(MISSES)} 降级")

    passed = agreement >= 0.95 and p50 < 50.0 and degraded == len(MISSES)
    print("PASS" if passed else "FAIL")
    return 0 if passed else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="向量层 20 条样本冒烟")
    parser.add_argument("--backend", default=None, help="numpy 或 hnswlib（默认读配置）")
    args = parser.parse_args()

    backend = args.backend or get_config().get("vector.backend", "numpy")
    try:
        return asyncio.run(_run(backend))
    except ValueError as exc:
        if backend != "numpy":
            print(f"{backend} 不可用（{exc}），回落 numpy")
            return asyncio.run(_run("numpy"))
        raise


if __name__ == "__main__":
    raise SystemExit(main())
