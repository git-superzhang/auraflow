"""模型预热/生命周期管理。

两类槽口（docs/03-模块/模型网关.md §4.6）：
  resident 常驻槽  — 加载后常驻显存，不限数量，由 keep_alive 控制自动回收时间
  exclusive 互斥槽 — 全局容量受限（默认 2，可配 model.exclusive_slot_capacity），
                     LRU 自动踢除最久没用的槽位让位给新模型。

只有 `caps.lifecycle=True` 的 Provider 执行真实 load/unload：
  Ollama      → keep_alive 控制
  llama.cpp   → slot-management API / /v1/load | /v1/unload
  云端        → lifecycle=False，ensure_loaded 退化为 ping，unload no-op
"""

from __future__ import annotations

import asyncio
import logging
from collections import OrderedDict
from typing import TYPE_CHECKING, Any

from app.config import get_config
from app.infra.providers.base import ProviderAdapter, ResolvedModel

if TYPE_CHECKING:
    from collections.abc import Awaitable

logger = logging.getLogger(__name__)


# 表示"需要文本生成/补全"的能力标签；decision-only 模型不应命中这些
_GENERATIVE_CAPS = frozenset({
    "chat", "completion", "stream", "generate", "embed", "embedding",
})


def _is_decision_only(model: ResolvedModel) -> bool:
    """判断模型是否只有 decision 能力（不支持 /api/generate 预热）。

    注册表里 capabilities 以逗号分隔字符串形式存储，resolver 会 split 成 list。
    decision-only 模型的 capabilities 包含 ``decision``，但不含任何生成/embedding 能力。
    """
    caps = set(model.capabilities or [])
    if not caps:
        return False
    return "decision" in caps and caps.isdisjoint(_GENERATIVE_CAPS)


class ExclusiveSlotTracker:
    """互斥槽：容量受限 + LRU 自动踢除。

    被踢模型只释放显存（调 adapter.unload），不广播通知。
    下次对该模型发起请求时 ensure_loaded 会自动重新加载。
    """

    def __init__(self, capacity: int) -> None:
        self._capacity = max(1, int(capacity))
        # model_key -> (adapter, keep_alive, is_embedding)
        self._loaded: OrderedDict[str, tuple[ProviderAdapter, Any, bool]] = OrderedDict()
        self._lock = asyncio.Lock()

    @property
    def capacity(self) -> int:
        return self._capacity

    @property
    def loaded_count(self) -> int:
        return len(self._loaded)

    @property
    def loaded_keys(self) -> frozenset[str]:
        return frozenset(self._loaded.keys())

    def is_loaded(self, model_key: str) -> bool:
        return model_key in self._loaded

    async def load(
        self,
        model_key: str,
        model_id: str,
        adapter: ProviderAdapter,
        *,
        keep_alive: Any,
        embedding: bool = False,
        timeout_s: float = 60.0,
    ) -> None:
        """确保模型在互斥槽中加载。

        容量满时 LRU 踢除最久没用的（队首），再加载新模型。
        """
        async with self._lock:
            # 已加载 → 移到末尾（刷新 LRU）
            if model_key in self._loaded:
                self._loaded.move_to_end(model_key)
                return

            # LRU 踢除直到有空闲
            while len(self._loaded) >= self._capacity:
                victim_key, (victim_adapter, _, victim_embedding) = self._loaded.popitem(last=False)
                try:
                    unload = getattr(victim_adapter, "unload", None)
                    if unload is not None:
                        await unload(victim_key, embedding=victim_embedding, timeout_s=timeout_s)
                except Exception as exc:  # noqa: BLE001 - 踢除失败不阻塞新加载
                    logger.warning(
                        "exclusive_slot_evict_failed",
                        extra={"event": "exclusive_slot_evict_failed",
                               "victim": victim_key, "error": str(exc)[:200]},
                    )
                logger.debug(
                    "exclusive_slot_evicted",
                    extra={"event": "exclusive_slot_evicted", "model": victim_key},
                )

            # 加载新模型
            load = getattr(adapter, "load", None)
            if load is None:
                return
            try:
                await load(model_id, keep_alive=keep_alive, embedding=embedding, timeout_s=timeout_s)
            except Exception as exc:  # noqa: BLE001
                logger.error(
                    "exclusive_slot_load_failed",
                    extra={"event": "exclusive_slot_load_failed",
                           "model": model_key, "error": str(exc)[:200]},
                )
                raise
            self._loaded[model_key] = (adapter, keep_alive, embedding)
            logger.debug(
                "exclusive_slot_loaded",
                extra={"event": "exclusive_slot_loaded",
                       "model": model_key, "total": len(self._loaded)},
            )

    async def unload(self, model_key: str, timeout_s: float = 60.0) -> None:
        """从互斥槽卸载指定模型（管理员显式操作）。"""
        async with self._lock:
            if model_key not in self._loaded:
                return
            adapter, _, embedding = self._loaded.pop(model_key)
            unload = getattr(adapter, "unload", None)
            if unload is not None:
                try:
                    await unload(model_key, embedding=embedding, timeout_s=timeout_s)
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "exclusive_slot_unload_failed",
                        extra={"event": "exclusive_slot_unload_failed",
                               "model": model_key, "error": str(exc)[:200]},
                    )


class WarmupManager:
    """按 Provider 能力 + 槽口类型分派的预热管理器。

    - resident 槽 → 内部 set 跟踪（无容量限制）
    - exclusive 槽 → ExclusiveSlotTracker（容量受限 + LRU）
    """

    def __init__(self) -> None:
        capacity = 2
        try:
            capacity = get_config().get_int("model.exclusive_slot_capacity", 2)
        except Exception:  # noqa: BLE001 - 初始化阶段 config 可能未就绪
            pass
        self._loaded: set[str] = set()          # resident
        self._exclusive = ExclusiveSlotTracker(capacity)
        self._lock = asyncio.Lock()

    @property
    def exclusive_capacity(self) -> int:
        return self._exclusive.capacity

    @property
    def exclusive_loaded_count(self) -> int:
        return self._exclusive.loaded_count

    def is_loaded(self, model_key: str, slot_type: str = "resident") -> bool:
        if slot_type == "exclusive":
            return self._exclusive.is_loaded(model_key)
        return model_key in self._loaded

    async def query_provider_loaded(
        self, adapter: ProviderAdapter, *, timeout_s: float = 5.0
    ) -> list[str]:
        """实时查询 Provider 端当前已加载的 model_id 列表。

        内部缓存 (self._loaded) 只是加速命中的线索，真相在 Provider 服务端。
        失败（Provider 不支持 / 探活超时）时返回空列表。
        """
        method = getattr(adapter, "list_loaded_models", None)
        if method is None:
            return []
        try:
            return await method(timeout_s=timeout_s)
        except Exception as exc:  # noqa: BLE001 - Provider 端不可用时返回空
            logger.debug(
                "provider_list_loaded_failed",
                extra={"event": "provider_list_loaded_failed",
                       "provider_type": getattr(adapter, "type", "?"),
                       "error_type": type(exc).__name__},
            )
            return []

    async def ensure_loaded(self, model: ResolvedModel, adapter: ProviderAdapter) -> None:
        """确保模型可用。

        - 非 lifecycle Provider → ping 后返回（Ollama/llama.cpp 的替代路径不会走到这里，
          因为它们都是 lifecycle=True；此分支留给云 Provider）
        - exclusive 槽 → ExclusiveSlotTracker.load（LRU + 容量）
        - resident 槽 → 普通 set + adapter.load

        注意：warmup 是 best-effort。如果 Provider 对 /api/generate 返回 4xx
        （例如 d1-2b 这类只有 decision 能力、不支持 generate 的模型），
        我们只记告警、不阻断请求——实际 endpoint（如 /v1/systemone）会按需自动加载。
        """
        if not getattr(adapter.caps, "lifecycle", False):
            try:
                await adapter.ping(timeout_s=min(3.0, model.timeout_s))
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "model_warmup_ping_failed",
                    extra={"event": "model_warmup_ping_failed",
                           "model": model.key, "error_type": type(exc).__name__},
                )
            return

        # decision-only 模型不支持 /api/generate 预热（Ollama 会返回 400
        # "does not support generate"），直接跳过 warmup，由后续真正的 endpoint
        # （如 /v1/systemone）按需自动加载。
        if _is_decision_only(model):
            logger.debug(
                "model_warmup_skipped_decision_only",
                extra={"event": "model_warmup_skipped", "model": model.key, "reason": "decision_only"},
            )
            return

        slot_type = getattr(model, "slot_type", "resident") or "resident"
        keep_alive = model.keep_alive or "30m"

        if slot_type == "exclusive":
            try:
                await self._exclusive.load(
                    model.key,
                    model.model_id,
                    adapter,
                    keep_alive=keep_alive,
                    embedding=model.is_embedding,
                    timeout_s=model.timeout_s,
                )
            except Exception as exc:  # noqa: BLE001 - 预热失败不阻断
                logger.warning(
                    "model_warmup_exclusive_failed",
                    extra={"event": "model_warmup_failed", "model": model.key,
                           "slot_type": "exclusive", "error_type": type(exc).__name__},
                )
            return

        # resident 槽
        async with self._lock:
            if model.key in self._loaded:
                return
            load = getattr(adapter, "load", None)
            if load is None:
                return
            try:
                await load(
                    model.model_id,
                    keep_alive=keep_alive,
                    embedding=model.is_embedding,
                )
            except Exception as exc:  # noqa: BLE001 - 预热失败不阻断请求
                logger.warning(
                    "model_warmup_resident_failed",
                    extra={"event": "model_warmup_failed", "model": model.key,
                           "slot_type": "resident", "error_type": type(exc).__name__},
                )
                # 不标记 _loaded：下次请求会重试 warmup，真正的 API 调用会按需自动加载
                return
            self._loaded.add(model.key)
            logger.debug(
                "model_loaded_resident",
                extra={"event": "model_loaded", "model": model.key, "slot_type": "resident"},
            )

    async def unload(self, model: ResolvedModel, adapter: ProviderAdapter) -> None:
        """显式卸载：**强制先调 Provider 端 unload**，再同步清理内部缓存。

        不依赖 self._loaded 是否包含 model.key —— 模型可能是服务端自己
        keep_alive 加载的（绕过了我们的 ensure_loaded），内部 set 查不到
        但 Provider 端是真的加载了。所以 unload **必须始终打到 Provider**，
        哪怕内部没有记录。
        """
        if not getattr(adapter.caps, "lifecycle", False):
            return
        slot_type = getattr(model, "slot_type", "resident") or "resident"

        # 先让 Provider 端真卸载
        unload_method = getattr(adapter, "unload", None)
        if unload_method is not None:
            try:
                await unload_method(model.model_id, embedding=model.is_embedding)
            except Exception as exc:  # noqa: BLE001 - Provider 端卸载失败仅告警
                logger.warning(
                    "model_unload_provider_failed",
                    extra={"event": "model_unload_provider_failed",
                           "model": model.key, "error": str(exc)[:200]},
                )
                # 失败后仍然清理内部 set —— 避免"内部以为已加载就不敢再卸载"
        else:
            logger.debug(
                "model_unload_no_unload_method",
                extra={"event": "model_unload_no_unload_method", "model": model.key},
            )

        # 再同步清理内部缓存（不依赖 set 里有没有）
        if slot_type == "exclusive":
            async with self._lock:
                self._exclusive._loaded.pop(model.key, None)  # type: ignore[attr-defined]
        else:
            async with self._lock:
                self._loaded.discard(model.key)

        logger.debug(
            "model_unloaded",
            extra={"event": "model_unloaded", "model": model.key, "slot_type": slot_type},
        )

    def invalidate(self) -> None:
        self._loaded.clear()
        self._exclusive._loaded.clear()
