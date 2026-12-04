"""认证工具：JWT（HS256）签发/校验与口令校验（docs/04-接口/API.md §2.2）。"""

from __future__ import annotations

import time
from typing import Any

import jwt
from passlib.context import CryptContext

from app.config import get_config

_ALGORITHM = "HS256"
_pwd_context = CryptContext(schemes=["argon2"], deprecated="auto")


class TokenError(Exception):
    """JWT 校验失败；code 对应契约错误码。"""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def _secret() -> str:
    cfg = get_config()
    if not cfg.jwt_secret:
        raise TokenError("token_invalid")
    return cfg.jwt_secret


def create_access_token(user_id: str, username: str) -> str:
    """签发 access token（TTL 取配置，默认 2h）。"""
    cfg = get_config()
    now = int(time.time())
    payload = {
        "sub": user_id,
        "username": username,
        "type": "access",
        "iat": now,
        "exp": now + cfg.jwt_access_ttl_s,
    }
    return jwt.encode(payload, _secret(), algorithm=_ALGORITHM)


def create_refresh_token(user_id: str, username: str) -> str:
    """签发 refresh token（TTL 取配置，默认 7d）。"""
    cfg = get_config()
    now = int(time.time())
    payload = {
        "sub": user_id,
        "username": username,
        "type": "refresh",
        "iat": now,
        "exp": now + cfg.jwt_refresh_ttl_s,
    }
    return jwt.encode(payload, _secret(), algorithm=_ALGORITHM)


def decode_token(token: str, *, expected_type: str = "access") -> dict[str, Any]:
    """校验签名/过期/类型；失败抛 TokenError(token_expired|token_invalid)。"""
    try:
        payload = jwt.decode(token, _secret(), algorithms=[_ALGORITHM])
    except jwt.ExpiredSignatureError as exc:
        raise TokenError("token_expired") from exc
    except jwt.PyJWTError as exc:
        raise TokenError("token_invalid") from exc
    if payload.get("type") != expected_type:
        raise TokenError("token_invalid")
    if not payload.get("sub"):
        raise TokenError("token_invalid")
    return payload


def hash_password(password: str) -> str:
    """生成 argon2 口令哈希（初始化管理员/测试用）。"""
    return _pwd_context.hash(password)


def verify_password(password: str, password_hash: str | None) -> bool:
    """校验口令；哈希缺失或格式不支持时返回 False（不泄露用户是否存在）。"""
    if not password_hash:
        return False
    try:
        return _pwd_context.verify(password, password_hash)
    except (ValueError, TypeError):
        return False
