"""ModelGateway fallback 链构建辅助模块。

从 model_gateway.py 拆出，封装"角色名/registry key → 有序候选链"的解析逻辑。
保持纯函数风格，所有依赖通过参数注入。
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from app.infra.gateway.context import CallContext, get_current_context
from app.infra.providers.base import (
    ROLE_NAMES,
    ModelNotConfigured,
    ModelNotRegistered,
    ProviderAdapter,
    ResolvedModel,
)

logger = logging.getLogger(__name__)


def build_anchor_keys(
    target: str,
    settings: Any,
) -> list[str]:
    """把角色名或 registry key 展开为有序候选 key 列表。

    - 优先检查 CallContext.model_overrides（运行时覆盖）
    - 角色名走 settings.model.binding(target) 获取 primary + fallback 链
    - 普通 key 直接包装为单元素列表
    - 去重保序，跳过空值
    """
    ctx: CallContext | None = get_current_context()
    if ctx and ctx.model_overrides and target in ctx.model_overrides:
        return [ctx.model_overrides[target]]

    if target in ROLE_NAMES:
        binding = settings.model.binding(target)
        keys = [binding.primary, *binding.fallback]
    else:
        keys = [target]

    ordered: list[str] = []
    for key in keys:
        if key and key not in ordered:
            ordered.append(key)
    return ordered


async def build_chain(
    target: str,
    settings: Any,
    resolver: Any,
) -> list[tuple[ResolvedModel, ProviderAdapter]]:
    """构建模型 fallback 链：把 target 解析为 [(ResolvedModel, ProviderAdapter), ...]。

    Args:
        target:       角色名（如 "fast"）或 registry key
        settings:     RuntimeSettings 实例（需暴露 .model.binding()）
        resolver:     RegistryResolver 实例（需实现 .resolve(key) -> ResolvedModel | None）

    Raises:
        ModelNotConfigured:  角色锚点未绑定任何模型（配置缺失）
        ModelNotRegistered:  目标 key 未在 registry 中注册
    """
    keys = build_anchor_keys(target, settings)
    if not keys and target in ROLE_NAMES:
        raise ModelNotConfigured(target)

    chain: list[tuple[ResolvedModel, ProviderAdapter]] = []
    for key in keys:
        resolved = await resolver.resolve(key)
        if resolved is None:
            logger.warning(
                "model_not_registered",
                extra={"event": "model_not_registered", "model": key, "target": target},
            )
            continue
        chain.append(resolved)

    if not chain:
        if target in ROLE_NAMES:
            raise ModelNotConfigured(target, f"已配置候选: {', '.join(keys)}")
        raise ModelNotRegistered(keys[0] if keys else target)
    return chain
