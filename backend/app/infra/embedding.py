"""Embedding 服务（docs/03-模块/搜索管线.md §8）。

通过 ModelGateway → Ollama `/api/embed` 调用。向量层使用双路径：
- `embed_query`：加 BGE 检索指令前缀（线上实时查询）；
- `embed_sample`：不加前缀（入库样本）。

BGE v1.5 上限 512 token，超长抛 `EmbeddingTooLong`，由上层降级 d1router。
"""

from __future__ import annotations

import json
import math
from typing import Any

from app.config import get_config
from app.infra.model_gateway import ModelGateway
from app.runtime_settings import get_runtime_settings

# BGE 中文检索指令前缀（v1.5 可选，保留可带来约 3~5% 精度提升）
BGE_QUERY_INSTRUCT = "为这个句子生成表示以用于检索相关文章："
BGE_MAX_TOKENS = 512


class EmbeddingTooLong(ValueError):
    """文本超过 embedding 模型上下文上限（按估算 token 判定）。"""


class EmbeddingMismatch(ValueError):
    """向量维度或模型与配置不符；禁止写入索引，避免静默写坏。"""


class EmbeddingCompatibilityError(EmbeddingMismatch):
    """已有向量空间与当前配置不兼容；调用方必须停止检索/切换，不能降级为混合检索。"""

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.details = details or {}


def model_key(value: str | None) -> str:
    """统一 registry key 与历史 Ollama 模型名的比较形式。"""
    text = str(value or "").strip()
    return text[:-7] if text.endswith(":latest") else text


def vector_dim(vector: Any) -> int:
    """读取已存储向量维度；损坏/空向量返回 0，不参与兼容性统计。"""
    if isinstance(vector, str):
        try:
            vector = json.loads(vector)
        except (ValueError, TypeError):
            return 0
    try:
        return len(vector or [])
    except TypeError:
        return 0


def assert_same_vector_space(
    vectors: list[Any], *, expected_model: str, expected_dim: int | None = None,
    scope: str = "knowledge",
) -> dict[str, Any]:
    """验证一批向量同模型同维度；返回实际模型/维度统计。

    空向量表示未完成 embed/迁移；只要存在 chunk 记录，就不能把缺失与有效向量
    当作完整空间进行检索。
    """
    expected = model_key(expected_model)
    models: dict[str, int] = {}
    dims: dict[int, int] = {}
    unlabelled = 0
    usable = 0
    missing = 0
    for item in vectors:
        stored_model = getattr(item, "embedding_model", None)
        raw_vector = getattr(item, "embedding", item)
        dim = vector_dim(raw_vector)
        if dim <= 0:
            missing += 1
            continue
        usable += 1
        if stored_model:
            models[str(stored_model)] = models.get(str(stored_model), 0) + 1
        else:
            unlabelled += 1
        dims[dim] = dims.get(dim, 0) + 1

    incompatible_models = sorted(
        name for name in models if expected and model_key(name) != expected
    )
    incompatible_dims = sorted(dim for dim in dims if expected_dim and dim != expected_dim)
    mixed_models = len({model_key(name) for name in models}) > 1
    mixed_dims = len(dims) > 1
    details = {
        "scope": scope,
        "expected_model": expected_model,
        "expected_dim": expected_dim,
        "stored_models": models,
        "unlabelled_vectors": unlabelled,
        "stored_dims": dims,
        "usable_vectors": usable,
        "missing_vectors": missing,
        "mixed_models": mixed_models,
        "mixed_dims": mixed_dims,
    }
    if missing and usable:
        raise EmbeddingCompatibilityError(
            f"{scope} 存在 {missing} 个缺失向量与 {usable} 个有效向量；"
            "迁移未完整完成，禁止部分空间检索",
            details=details,
        )
    # 未标记的历史 chunks 可与唯一已知模型共存；已知模型冲突仍必须阻断。
    if incompatible_models or incompatible_dims or mixed_models or mixed_dims:
        raise EmbeddingCompatibilityError(
            f"{scope} 向量空间不兼容：models={models}, dims={dims}, "
            f"unlabelled={unlabelled}, expected={expected_model}/{expected_dim}；"
            "请先完成重嵌，禁止混合检索",
            details=details,
        )
    return details


def estimate_tokens(text: str) -> int:
    """无 tokenizer 时的保守估算：CJK 1 字≈1 token，其余 4 字符≈1 token。"""
    if not text:
        return 0
    cjk = sum(
        1
        for char in text
        if "\u4e00" <= char <= "\u9fff" or "\u3040" <= char <= "\u30ff"
    )
    return cjk + math.ceil((len(text) - cjk) / 4)


def _ensure_within_limit(text: str) -> None:
    tokens = estimate_tokens(text)
    if tokens > BGE_MAX_TOKENS:
        raise EmbeddingTooLong(
            f"文本约 {tokens} token，超过 embedding 上限 {BGE_MAX_TOKENS}"
        )


class EmbeddingService:
    def __init__(self, gateway: ModelGateway, *, default_model: str | None = None) -> None:
        cfg = get_config()
        self.gateway = gateway
        # 优先使用运行时 embedding 锚点；未加载时回退 properties
        self.default_model = (
            default_model
            or get_runtime_settings().model.embedding.primary
            or cfg.get("search.embedding.default", "bge-base-zh")
        )

    async def embed(self, texts: list[str], *, model: str | None = None) -> list[list[float]]:
        if not texts:
            return []
        return await self.gateway.embed(model or self.default_model, texts)

    async def embed_query(self, text: str, *, model: str | None = None) -> list[float]:
        """线上查询：加检索指令前缀，超长抛 EmbeddingTooLong。"""
        prompt = BGE_QUERY_INSTRUCT + text
        _ensure_within_limit(prompt)
        vectors = await self.gateway.embed(model or self.default_model, [prompt])
        if not vectors:
            raise ValueError("embedding 返回空结果")
        return [float(value) for value in vectors[0]]

    async def embed_sample(self, text: str, *, model: str | None = None) -> list[float]:
        """入库样本：不加前缀，超长抛 EmbeddingTooLong。"""
        _ensure_within_limit(text)
        vectors = await self.gateway.embed(model or self.default_model, [text])
        if not vectors:
            raise ValueError("embedding 返回空结果")
        return [float(value) for value in vectors[0]]

    @staticmethod
    def similarity(query: list[float], docs: list[list[float]]) -> list[float]:
        """查询向量与候选向量的余弦相似度列表。"""
        scores: list[float] = []
        norm_query = math.sqrt(sum(value * value for value in query))
        for vector in docs:
            if len(vector) != len(query):
                raise ValueError("向量维度不一致")
            norm_doc = math.sqrt(sum(value * value for value in vector))
            if norm_query == 0.0 or norm_doc == 0.0:
                scores.append(0.0)
                continue
            dot = sum(a * b for a, b in zip(query, vector))
            scores.append(dot / (norm_query * norm_doc))
        return scores
