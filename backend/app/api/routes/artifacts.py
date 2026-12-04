"""API 路由：执行产物查询、预览与安全下载（P1-4）。

下载前统一做路径规范化，确保文件仍位于 Artifact 根目录内，避免任意文件读取。
"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse

from app.api.deps import require_user
from app.db import repo

router = APIRouter(
    prefix="/api/artifacts",
    tags=["artifacts"],
    dependencies=[Depends(require_user)],
)

_ARTIFACT_ROOT = Path("data/artifacts").resolve()
_PREVIEW_LIMIT = 200_000

_EXTENSIONS = {
    "batch_output": ".json",
    "batch_report": ".md",
}
_MEDIA_TYPES = {
    "batch_output": "application/json",
    "batch_report": "text/markdown; charset=utf-8",
}


def _safe_path(storage_path: str) -> Path:
    path = Path(storage_path).resolve()
    if not path.is_relative_to(_ARTIFACT_ROOT):
        raise HTTPException(
            status_code=400,
            detail={"code": "validation_error", "message": "产物路径非法"},
        )
    if not path.is_file():
        raise HTTPException(
            status_code=404,
            detail={"code": "not_found", "message": "产物文件不存在"},
        )
    return path


async def _require_artifact(artifact_id: str) -> dict:
    row = await repo.get_artifact(artifact_id)
    if row is None:
        raise HTTPException(
            status_code=404,
            detail={"code": "not_found", "message": "产物不存在"},
        )
    return row


@router.get("/{artifact_id}")
async def get_artifact(
    artifact_id: str,
    preview: bool = Query(default=False),
) -> dict:
    """产物元数据；preview=true 时附带受限长度的文本内容。"""
    row = await _require_artifact(artifact_id)
    path = _safe_path(row["storage_path"])
    data = {
        "artifact_id": row["artifact_id"],
        "run_id": row["run_id"],
        "kind": row["kind"],
        "content_hash": row["content_hash"],
        "size": path.stat().st_size,
        "meta": row["meta"],
        "created_at": row["created_at"],
        "download_url": f"/api/artifacts/{artifact_id}/download",
        "preview": None,
    }
    if preview:
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            text = ""
        data["preview"] = text[:_PREVIEW_LIMIT]
        data["preview_truncated"] = len(text) > _PREVIEW_LIMIT
    return data


@router.get("/{artifact_id}/download")
async def download_artifact(artifact_id: str) -> FileResponse:
    """安全下载产物文件。"""
    row = await _require_artifact(artifact_id)
    path = _safe_path(row["storage_path"])
    ext = _EXTENSIONS.get(row["kind"], path.suffix or ".bin")
    filename = f"{row['kind']}_{artifact_id[:8]}{ext}"
    return FileResponse(
        path,
        media_type=_MEDIA_TYPES.get(row["kind"], "application/octet-stream"),
        filename=filename,
        headers={"X-Content-Type-Options": "nosniff"},
    )
