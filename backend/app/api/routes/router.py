"""路由服务对外接口（docs/04-接口/API.md §9）。

供外部程序直接调用意图路由，并返回是否使用了生成式兜底模型。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from app.api.deps import get_router_service, require_user
from app.schemas.router import RouteRequest, RouteResult

router = APIRouter(
    prefix="/api/router",
    tags=["router"],
    dependencies=[Depends(require_user)],
)


@router.post("/route", response_model=RouteResult)
async def route_state(
    payload: RouteRequest,
    service: Any = Depends(get_router_service),
) -> RouteResult:
    """对用户原始输入做意图识别。

    低置信时按运行时配置调用兜底生成式模型；响应中的 `source`
    标明最终结果来自 `d1router` 还是 `generative`。
    """
    return await service.route(payload.state, task=payload.task)
