"""一次性迁移：向量层 embedding 从 bge-m3(1024) 切到 bge-base-zh:latest(768)。

步骤：
1. 导出 emb_index.json 中所有 protected=true 样本与 override.json（同样受保护）的 text + label；
2. 清空 emb_index.json / override.json 与文本哈希去重表；
3. 删除 emb_index.bin / *.hnsw 等可丢弃缓存；
4. 用新模型重新 embed（不加检索前缀）写回，protected 保持 true；
5. 清空各 task 的 sim_window / gap_window，阈值回到默认值。

新旧向量不可混用：本脚本不做维度转换，也不保留双模型并存。
用法：cd backend && python3 scripts/migrate_embed.py [--dry-run]
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import get_config  # noqa: E402
from app.infra.embedding import EmbeddingService, EmbeddingTooLong  # noqa: E402
from app.infra.model_gateway import ModelGateway  # noqa: E402
from app.infra.vector_layer import _encode_vector  # noqa: E402
from app.infra.vector_store import VectorStore  # noqa: E402

_CACHE_PATTERNS = ("emb_index.bin", "*.hnsw", "*.hnsw.meta.json", "*.bin.meta.json")


def _remove_caches(root: Path) -> list[str]:
    removed: list[str] = []
    for pattern in _CACHE_PATTERNS:
        for path in root.glob(pattern):
            if path.is_file():
                path.unlink()
                removed.append(path.name)
    return removed


async def _migrate(dry_run: bool) -> int:
    cfg = get_config()
    root = Path(cfg.get("vector.data_dir") or "data/vector")
    model = cfg.get("vector.embedding_model", "bge-base-zh:latest")
    dim = cfg.get_int("vector.dim", 768)

    store = VectorStore(root, cfg)
    store.load()
    protected = [item for item in store.iter_items() if item.get("protected")]
    overrides: list[dict] = []
    for task in store.task_names():
        overrides.extend(store.list_overrides(task))
    seen: set[str] = set()
    unique_overrides: list[dict] = []
    for item in overrides:
        if item["id"] in seen:
            continue
        seen.add(item["id"])
        unique_overrides.append(item)
    overrides = unique_overrides
    print(
        f"data_dir={root}  model={model}  dim={dim}  "
        f"protected={len(protected)}  overrides={len(overrides)}"
    )

    if dry_run:
        for item in protected:
            print(f"  [dry-run] task={item.get('task')} label={item.get('label')} id={item.get('id')}")
        for item in overrides:
            print(f"  [dry-run] override task={item.get('task')} label={item.get('label')} id={item.get('id')}")
        return 0

    exported = [
        {
            "id": item["id"],
            "tenant": item.get("tenant", ""),
            "task": item["task"],
            "text": item.get("text", ""),
            "text_hash": item["text_hash"],
            "label": item["label"],
            "source": item.get("source", "auto"),
            "weight": item.get("weight", 1.0),
        }
        for item in protected
    ]
    exported_overrides = [
        {
            "id": item["id"],
            "tenant": item.get("tenant", ""),
            "task": item["task"],
            "text": item.get("text", ""),
            "text_hash": item["text_hash"],
            "label": item["label"],
        }
        for item in overrides
    ]

    cleared = store.clear_embeddings()
    cleared_overrides = store.clear_overrides()
    removed = _remove_caches(root)
    print(
        f"已清空 emb_index：{cleared} 条、override：{cleared_overrides} 条；"
        f"删除缓存：{removed or '无'}"
    )

    gateway = ModelGateway.from_config()
    embedder = EmbeddingService(gateway)
    written = 0
    skipped = 0
    try:
        for meta, is_override in [
            *((item, False) for item in exported),
            *((item, True) for item in exported_overrides),
        ]:
            text = str(meta["text"])
            if not text.strip():
                skipped += 1
                continue
            try:
                vector = await embedder.embed_sample(text, model=model)
            except EmbeddingTooLong:
                skipped += 1
                print(f"  skip too-long: {meta['id']}")
                continue
            if len(vector) != dim:
                raise SystemExit(
                    f"dimension mismatch：{meta['id']} 实际 {len(vector)} != 期望 {dim}"
                )
            payload = {
                **meta,
                "vector": _encode_vector(vector),
                "embedding_model": model,
                "protected": True,
                "status": "active",
            }
            if is_override:
                store.append_override(payload)
            else:
                store.append(payload, status="active")
            written += 1
    finally:
        if hasattr(gateway, "aclose"):
            await gateway.aclose()

    reset = store.reset_thresholds()
    print(f"重嵌完成：写入 {written} 条，跳过 {skipped} 条；阈值重置 {len(reset)} 个 task")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="向量层 embedding 全量重嵌迁移")
    parser.add_argument("--dry-run", action="store_true", help="只列出待重嵌样本，不写入")
    args = parser.parse_args()
    return asyncio.run(_migrate(args.dry_run))


if __name__ == "__main__":
    raise SystemExit(main())
