"""API 依赖：请求 ID、JWT 鉴权与运行时组件访问（docs/04-接口/API.md §2）。"""

from __future__ import annotations

from typing import Any

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.api.errors import ApiError
from app.api.security import TokenError, decode_token
from app.services.api_keys import ApiKeyPrincipal, authenticate

_bearer = HTTPBearer(auto_error=False)


async def require_api_key(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> ApiKeyPrincipal:
    if credentials is None or not credentials.credentials:
        raise ApiError("api_key_invalid", status_code=401, message="缺少 Bearer API Key")
    return await authenticate(credentials.credentials)


async def require_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> dict[str, Any]:
    """校验 Bearer access token；失败抛统一 401。"""
    if credentials is None or not credentials.credentials:
        raise ApiError("unauthorized")
    try:
        return decode_token(credentials.credentials, expected_type="access")
    except TokenError as exc:
        raise ApiError(exc.code) from exc


def get_request_id(request: Request) -> str:
    return getattr(request.state, "request_id", "") or ""


def get_chat_service(request: Request) -> Any:
    return request.app.state.chat_service


def get_task_service(request: Request) -> Any:
    return request.app.state.task_service


def get_registry(request: Request) -> Any:
    return request.app.state.registry


def get_knowledge_service(request: Request) -> Any:
    return request.app.state.knowledge_service


def get_router_service(request: Request) -> Any:
    return request.app.state.router_service
