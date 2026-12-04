"""API 路由：Schedule 周期调度（P1-3）。"""

from __future__ import annotations

from fastapi import APIRouter, Body, Depends, Request

from app.api.deps import require_user

router = APIRouter(
    prefix="/api/schedules",
    tags=["schedules"],
    dependencies=[Depends(require_user)],
)


def _service(request: Request):
    service = getattr(request.app.state, "schedule_service", None)
    if service is None:
        from fastapi import HTTPException

        raise HTTPException(
            status_code=503, detail={"code": "internal", "message": "调度服务未就绪"}
        )
    return service


@router.get("")
async def list_schedules(request: Request) -> dict:
    return await _service(request).list()


@router.post("", status_code=201)
async def create_schedule(request: Request, body: dict = Body(...)) -> dict:
    return await _service(request).create(body)


@router.get("/{schedule_id}")
async def get_schedule(schedule_id: str, request: Request) -> dict:
    return await _service(request).get(schedule_id)


@router.patch("/{schedule_id}")
async def update_schedule(
    schedule_id: str, request: Request, body: dict = Body(...)
) -> dict:
    return await _service(request).update(schedule_id, body)


@router.delete("/{schedule_id}")
async def delete_schedule(schedule_id: str, request: Request) -> dict:
    return await _service(request).delete(schedule_id)


@router.post("/{schedule_id}/run-now")
async def run_schedule_now(schedule_id: str, request: Request) -> dict:
    return await _service(request).run_now(schedule_id)
