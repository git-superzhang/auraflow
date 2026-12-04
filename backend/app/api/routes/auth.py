"""认证路由（docs/04-接口/API.md §3）。"""

from __future__ import annotations

import hashlib

from fastapi import APIRouter

from app.api.errors import ApiError
from app.api.security import (
    TokenError,
    create_access_token,
    create_refresh_token,
    decode_token,
    verify_password,
)
from app.config import get_config
from app.schemas.auth import LoginRequest, RefreshRequest, TokenResponse

router = APIRouter(prefix="/api/auth", tags=["auth"])


def _user_id(username: str) -> str:
    """单管理员用户名派生稳定 user_id（UUID 风格 32 位 hex）。"""
    return hashlib.sha256(username.encode("utf-8")).hexdigest()[:32]


def _issue(username: str) -> TokenResponse:
    cfg = get_config()
    user_id = _user_id(username)
    return TokenResponse(
        access_token=create_access_token(user_id, username),
        refresh_token=create_refresh_token(user_id, username),
        expires_in=cfg.jwt_access_ttl_s,
    )


@router.post("/login", response_model=TokenResponse)
async def login(body: LoginRequest) -> TokenResponse:
    """用户名口令登录；失败统一 invalid_credentials，不泄露用户是否存在。"""
    cfg = get_config()
    if body.username != cfg.admin_username or not verify_password(
        body.password, cfg.admin_password_hash
    ):
        raise ApiError("invalid_credentials")
    return _issue(body.username)


@router.post("/refresh", response_model=TokenResponse)
async def refresh(body: RefreshRequest) -> TokenResponse:
    """用 refresh token 换发新的 access + refresh。"""
    try:
        payload = decode_token(body.refresh_token, expected_type="refresh")
    except TokenError as exc:
        raise ApiError(exc.code) from exc
    return _issue(str(payload.get("username") or get_config().admin_username))
