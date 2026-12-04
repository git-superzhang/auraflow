"""Knowledge 路由（docs/04-接口/API.md §7.3）。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from app.api.deps import get_knowledge_service, require_user
from app.api.errors import ApiError
from app.infra.embedding import EmbeddingCompatibilityError

router = APIRouter(prefix="/api/knowledge", tags=["knowledge"])


class KnowledgeSearchRequest(BaseModel):
    query: str = Field(min_length=1)
    top_k: int = Field(default=3, ge=1, le=20)
    embedding_model: str | None = None


@router.get("/embedding-paths")
async def get_embedding_paths(
    request: Request,
    service=Depends(get_knowledge_service),
    _user: dict = Depends(require_user),
) -> dict[str, Any]:
    """三条路径的实际配置与兼容性；重嵌进度/断点续跑明确为未实现。"""
    result = await service.embedding_paths()
    layer = getattr(request.app.state, "vector_layer", None)
    if layer is not None and hasattr(layer, "compatibility_status"):
        router_status = layer.compatibility_status()
        result["router_vector"].update(router_status)
    return result


@router.post("/search")
async def search_knowledge(
    body: KnowledgeSearchRequest,
    service=Depends(get_knowledge_service),
    _user: dict = Depends(require_user),
) -> dict[str, Any]:
    """混合检索：向量为主，FTS5 关键词加权合并；不兼容时禁止混合检索。"""
    try:
        hits = await service.search(
            body.query, top_k=body.top_k, embedding_model=body.embedding_model
        )
    except EmbeddingCompatibilityError as exc:
        raise ApiError(
            "embedding_space_incompatible",
            status_code=409,
            message=str(exc),
            details={**exc.details, "action": "complete_reembed_first"},
        ) from exc
    return {
        "items": [
            {
                "chunk_id": hit.chunk_id,
                "document_id": hit.document_id,
                "text": hit.text,
                "score": round(hit.score, 4),
                "position": list(hit.position),
            }
            for hit in hits
        ]
    }
