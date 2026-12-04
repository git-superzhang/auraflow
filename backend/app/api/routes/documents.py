"""Document 路由（docs/04-接口/API.md §7.1、§7.2）。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile
from fastapi.responses import JSONResponse

from app.api.deps import get_knowledge_service, get_task_service, require_user
from app.api.errors import ApiError
from app.infra.embedding import EmbeddingCompatibilityError
from app.schemas.task import TaskCreateRequest
from app.services.knowledge import DocumentTooLarge, UnsupportedDocumentType

router = APIRouter(prefix="/api/documents", tags=["documents"])


@router.get("")
async def list_documents(
    service=Depends(get_knowledge_service),
    _user: dict = Depends(require_user),
    status: str | None = Query(default=None),
    tag: str | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> dict:
    """文档分页列表，支持状态与标签过滤。"""
    return await service.list_documents(
        status=status, tag=tag, limit=limit, offset=offset
    )


@router.delete("/{document_id}")
async def delete_document(
    document_id: str,
    service=Depends(get_knowledge_service),
    _user: dict = Depends(require_user),
) -> dict:
    """删除文档、分块与上传文件（FTS 索引同步删除）。"""
    deleted = await service.delete_document(document_id)
    if not deleted:
        raise ApiError("not_found", message="文档不存在")
    return {"document_id": document_id, "deleted": True}


@router.post("", status_code=201)
async def upload_document(
    file: UploadFile = File(...),
    tags: str | None = Form(default=None),
    service=Depends(get_knowledge_service),
    task_service=Depends(get_task_service),
    _user: dict = Depends(require_user),
) -> JSONResponse:
    """上传文档并异步解析（uploaded → parsing → ready/failed）。"""
    filename = file.filename or "untitled"
    data = await file.read()
    tag_list = [item.strip() for item in (tags or "").split(",") if item.strip()]

    try:
        document, file_path, kind, created = await service.ingest(
            filename, data, tag_list
        )
    except (UnsupportedDocumentType, DocumentTooLarge) as exc:
        raise ApiError("validation_error", message=str(exc)) from exc
    except EmbeddingCompatibilityError as exc:
        raise ApiError(
            "embedding_space_incompatible",
            status_code=409,
            message=str(exc),
            details={**exc.details, "action": "complete_reembed_first"},
        ) from exc

    if created:
        await task_service.create(
            TaskCreateRequest(
                agent_id="document",
                input={
                    "document_id": document.id,
                    "file_path": file_path,
                    "kind": kind,
                    "filename": filename,
                    "tags": tag_list,
                },
                tier="background",
            )
        )

    return JSONResponse(
        {
            "document_id": document.id,
            "filename": document.filename,
            "status": document.status,
        },
        status_code=201,
    )
