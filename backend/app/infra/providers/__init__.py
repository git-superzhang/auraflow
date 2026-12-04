"""Provider 适配层（docs/03-模块/模型网关.md §6）。

对外只暴露协议与错误族；具体适配器由 `resolver` 按注册表装配。
"""

from app.infra.providers.base import (
    ChatOptions,
    ClientError,
    ModelNotConfigured,
    ModelNotRegistered,
    ModelTimeoutError,
    NetworkError,
    ProviderAdapter,
    ProviderCapabilities,
    ProviderError,
    ProviderModelRef,
    ProviderType,
    ResolvedModel,
    ServerError,
)

__all__ = [
    "ChatOptions",
    "ClientError",
    "ModelNotConfigured",
    "ModelNotRegistered",
    "ModelTimeoutError",
    "NetworkError",
    "ProviderAdapter",
    "ProviderCapabilities",
    "ProviderError",
    "ProviderModelRef",
    "ProviderType",
    "ResolvedModel",
    "ServerError",
]
