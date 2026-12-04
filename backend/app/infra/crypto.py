"""Provider 密钥的对称加密与掩码（P6 §9.5）。

密钥来源优先级：
1. 环境变量 `PROVIDER_SECRET_KEY`（Fernet key 或任意口令，内部派生）；
2. 回退 `AURAFLOW_JWT_SECRET`；
3. 最终回退固定开发口令（仅影响本地密钥可读性，不影响其他数据）。
"""

from __future__ import annotations

import base64
import hashlib
import os

from cryptography.fernet import Fernet, InvalidToken


def _derive_key(seed: str) -> bytes:
    digest = hashlib.sha256(seed.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest)


def _fernet() -> Fernet:
    seed = (
        os.getenv("PROVIDER_SECRET_KEY")
        or os.getenv("AURAFLOW_JWT_SECRET")
        or "auraflow-provider-secret"
    )
    # 兼容用户直接传入合法 Fernet key 的情况
    try:
        return Fernet(seed.encode("utf-8"))
    except Exception:  # noqa: BLE001 - 非 Fernet key 时按口令派生
        return Fernet(_derive_key(seed))


def encrypt_secret(value: str | None) -> str | None:
    if not value:
        return None
    return _fernet().encrypt(value.encode("utf-8")).decode("utf-8")


def decrypt_secret(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return _fernet().decrypt(value.encode("utf-8")).decode("utf-8")
    except (InvalidToken, ValueError):
        # 密钥变更/历史明文：原样返回，便于用户重填时不丢配置
        return value


def mask_secret(value: str | None) -> str | None:
    if not value:
        return None
    if len(value) <= 6:
        return "***"
    return f"{value[:3]}***{value[-3:]}"
