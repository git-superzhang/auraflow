"""受控出站 HTTP 目标校验（Webhook / HTTP 工具共用）。"""

from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlparse

from app.api.errors import ApiError


def validate_public_http_url(url: str, *, allow_private: bool = False) -> str:
    """只允许 http(s)；默认阻断 loopback、链路本地、私网和保留地址。

    可信内网确需投递时，由管理员显式配置 `webhook.allow_private=true`，
    而不是把“内网可信”自动等同于“任意 URL 可访问”。
    """
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ApiError("validation_error", message="URL 必须是合法 http(s) 地址")
    if parsed.username or parsed.password:
        raise ApiError("validation_error", message="URL 不允许包含凭据")
    if allow_private:
        return url
    host = parsed.hostname
    try:
        addresses = {item[4][0] for item in socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80))}
    except socket.gaierror as exc:
        raise ApiError("validation_error", message="URL 主机无法解析") from exc
    for address in addresses:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
        ):
            raise ApiError("validation_error", message="默认禁止访问内网/保留地址；如确需访问请显式允许私网")
    return url
