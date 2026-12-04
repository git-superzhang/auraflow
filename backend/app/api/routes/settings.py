"""运行时配置路由（通用对话的模型 / 联网搜索参数）。

- GET  /api/settings   读取当前值与默认值
- PUT  /api/settings   校验并持久化，立即生效
- POST /api/settings/reset 一键恢复默认
"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.api.deps import require_user
from app.api.errors import ApiError
from app.db import repo
from app.infra.embedding import model_key, vector_dim
from app.runtime_settings import get_runtime_settings
from app.schemas.settings import RuntimeSettingsPayload, SettingsResponse

router = APIRouter(prefix="/api/settings", tags=["settings"])


def _response(current: RuntimeSettingsPayload) -> SettingsResponse:
    return SettingsResponse(current=current, defaults=get_runtime_settings().defaults())


async def _get_model_dim(key: str | None) -> int | None:
    """从注册表取模型的 dim 字段；未注册或无 dim 时返回 None（跳过校验）。"""
    if not key:
        return None
    try:
        row = await repo.get_registered_model(key)
    except Exception:  # noqa: BLE001 - 老数据或 repo 不可用时跳过
        return None
    if row is None:
        return None
    dim = getattr(row, "dim", None)
    return int(dim) if dim else None


@router.get("", response_model=SettingsResponse)
async def get_settings(_user: dict = Depends(require_user)) -> SettingsResponse:
    """返回当前运行时配置与默认值。"""
    return _response(get_runtime_settings().payload)


@router.put("", response_model=SettingsResponse)
async def update_settings(
    body: RuntimeSettingsPayload,
    confirm_reembed: int = 0,
    _user: dict = Depends(require_user),
) -> SettingsResponse:
    """保存运行时配置（校验通过后立即生效并持久化）。

    切换 Embedding 锚点到维度不同的模型时，需要 `confirm_reembed=1` 显式确认。
    维度相同（或任一方无 dim 信息）时允许直接切换；当前无索引时也允许直接切换。
    """
    current = get_runtime_settings().payload
    cur_embed = current.model.embedding.primary
    target = body.model.embedding.primary

    if target != cur_embed:
        cur_dim = await _get_model_dim(cur_embed)
        target_dim = await _get_model_dim(target)
        chunks = await repo.list_all_chunks()
        usable = [chunk for chunk in chunks if vector_dim(chunk.embedding) > 0]
        stored_models = sorted({
            model_key(chunk.embedding_model)
            for chunk in usable if chunk.embedding_model
        })
        stored_dims = sorted({vector_dim(chunk.embedding) for chunk in usable})
        # 缺少模型标记的历史数据无法证明与目标语义空间相同，切换模型前必须重嵌。
        unmarked = any(
            not chunk.embedding_model for chunk in usable
        )
        same_model = (
            not unmarked
            and (
                not stored_models
                or (len(stored_models) == 1 and model_key(target) == stored_models[0])
            )
        )
        # target_dim 同时覆盖无模型标记的历史数据；不能用旧锚点 dim 判断重嵌后的新空间。
        same_dim = not stored_dims or target_dim is None or target_dim in stored_dims

        # 已有向量时，confirm_reembed 不能跳过迁移：否则新文档会与旧空间混用。
        if usable and (not same_model or not same_dim or len(stored_dims) > 1):
            raise ApiError(
                "embedding_reembed_required",
                status_code=409,
                message=(
                    "目标 Embedding 与现有知识向量空间不兼容；"
                    "请先通过 reindex_vectors 指定目标模型完成全量重嵌，"
                    "当前禁止切换、追加或混合检索"
                ),
                details={
                    "current_embedding": cur_embed,
                    "current_dim": cur_dim,
                    "target_embedding": target,
                    "target_dim": target_dim,
                    "stored_models": stored_models,
                    "stored_dims": stored_dims,
                    "chunk_count": len(usable),
                    "action": "reembed_first",
                    "confirm_reembed_bypasses": False,
                    "progress_implemented": False,
                },
            )

        # 空库或无有效向量：保留原确认语义，允许显式确认后切换。
        if not usable and cur_dim is not None and target_dim is not None and cur_dim != target_dim:
            if not confirm_reembed:
                raise ApiError(
                    "validation_error",
                    message=(
                        f"Embedding 维度变更：当前 {cur_dim} 维 → 目标 {target_dim} 维。"
                        "当前没有可用旧向量，可显式确认后切换。"
                    ),
                    details={
                        "current_embedding": cur_embed,
                        "current_dim": cur_dim,
                        "target_embedding": target,
                        "target_dim": target_dim,
                        "action": "confirm_reembed",
                    },
                )

    saved = await get_runtime_settings().save(body)
    return _response(saved)


@router.post("/reset", response_model=SettingsResponse)
async def reset_settings(_user: dict = Depends(require_user)) -> SettingsResponse:
    """一键恢复默认配置（删除持久化记录）。"""
    current = await get_runtime_settings().reset()
    return _response(current)
