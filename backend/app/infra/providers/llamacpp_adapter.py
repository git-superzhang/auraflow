"""LlamaCpp 适配器（llama-server slot-management 支持）。

复用 OpenAICompatAdapter 的 chat/stream/embed 协议（llama.cpp 开的就是 /v1/*），
额外启用 lifecycle 能力：支持运行时 load/unload 模型 + keep_alive + 槽位管理。

llama-server 加载/卸载接口（任选其一，两级兜底）：
  1) POST /v1/slot-management  { action, model_id, alias, slot_id? }
  2) POST /v1/load            { model_id, alias }
     POST /v1/unload          { alias }
"""

from __future__ import annotations

import logging
from typing import Any

from app.infra.providers.base import ProviderCapabilities
from app.infra.providers.openai_compat import OpenAICompatAdapter

logger = logging.getLogger(__name__)


class LlamaCppAdapter(OpenAICompatAdapter):
    """llama-server 适配器 — 复用 OpenAI 兼容协议，追加 lifecycle。"""

    def __init__(
        self,
        base_url: str,
        *,
        timeout_s: float = 60.0,
        api_key: str | None = None,
    ) -> None:
        super().__init__(
            base_url,
            provider_type="llamacpp",
            api_key=api_key,
            timeout_s=timeout_s,
        )
        # 覆盖父类 caps：llama.cpp 支持生命周期管理
        self.caps = ProviderCapabilities(
            chat=True,
            stream=True,
            embeddings=True,
            lifecycle=True,    # ← 关键差异
            json_schema=False,
            list_models=True,
        )

    async def list_loaded_models(self, *, timeout_s: float = 10.0) -> list[str]:
        """从 OpenAI 兼容 `/v1/models` 里过滤 status.value=loaded 的 id。

        你的 llama.cpp 部署（NAS 上）返回结构：
          {"data": [{"id": "d1-2b", "status": {"value": "loaded"}, ...}, ...]}

        兼容三种可能格式：
        1. 新版：data[i].status.value == "loaded"
        2. 旧版：data[i].status == "loaded"
        3. 兜底：list_models 列出的 id 全都算 loaded（部分旧 llama.cpp 不返回 status 字段）
        """
        try:
            data = await self._request_json("GET", "/v1/models", timeout_s=timeout_s)
        except Exception as exc:  # noqa: BLE001
            logger.debug(
                "llamacpp_list_models_failed",
                extra={"event": "llamacpp_list_models_failed", "error": str(exc)[:200]},
            )
            return []

        items = data.get("data") if isinstance(data, dict) else None
        if not isinstance(items, list):
            return []

        loaded: list[str] = []
        any_status_field = False
        for item in items:
            if not isinstance(item, dict):
                continue
            model_id = str(item.get("id") or "")
            if not model_id:
                continue
            status_field = item.get("status")
            if status_field is not None:
                any_status_field = True
                # 新版嵌套对象 {"value": "loaded"}
                if isinstance(status_field, dict):
                    value = str(status_field.get("value") or "").lower()
                    if value == "loaded":
                        loaded.append(model_id)
                # 旧版直接字符串
                elif isinstance(status_field, str) and status_field.lower() == "loaded":
                    loaded.append(model_id)
            else:
                # 没有 status 字段 —— 保守处理
                pass

        # 如果所有模型都没带 status 字段，退化为：全部算 loaded（单进程 load-on-startup 模式）
        if not any_status_field and items:
            for item in items:
                if isinstance(item, dict):
                    mid = str(item.get("id") or "")
                    if mid:
                        loaded.append(mid)

        return loaded

    # ---- 生命周期 ----

    async def _load_via_slot_management(self, model_id: str, alias: str | None) -> bool:
        """走 /v1/slot-management；成功返回 True。"""
        payload: dict[str, Any] = {"action": "load", "model_id": model_id}
        if alias:
            payload["alias"] = alias
        try:
            await self._request_json(
                "POST", "/v1/slot-management", json_body=payload, timeout_s=30.0
            )
            return True
        except Exception as exc:  # noqa: BLE001 - 兜底到简单接口
            logger.info(
                "llamacpp_slot_management_fallback",
                extra={"event": "llamacpp_slot_management_fallback",
                       "model_id": model_id, "error_type": type(exc).__name__},
            )
            return False

    async def _load_via_simple(self, model_id: str, alias: str | None) -> bool:
        """兜底：走 /v1/load。"""
        payload: dict[str, Any] = {"model_id": model_id}
        if alias:
            payload["alias"] = alias
        try:
            await self._request_json("POST", "/v1/load", json_body=payload, timeout_s=30.0)
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "llamacpp_simple_load_failed",
                extra={"event": "llamacpp_simple_load_failed",
                       "model_id": model_id, "error": str(exc)[:200]},
            )
            return False

    async def load(
        self,
        model_id: str,
        *,
        keep_alive: str | int = "30m",
        embedding: bool = False,
        timeout_s: float = 60.0,
    ) -> None:
        """加载模型到 llama-server slot。

        keep_alive / embedding 对 llama.cpp 无影响（llama.cpp 单进程 slot 常驻），
        但保留签名与 OllamaAdapter 一致。
        """
        alias = model_id.split("/")[-1].split(".")[0] if "/" in model_id else model_id
        if await self._load_via_slot_management(model_id, alias):
            return
        if await self._load_via_simple(model_id, alias):
            return
        logger.warning(
            "llamacpp_load_failed_all_paths",
            extra={"event": "llamacpp_load_failed_all_paths", "model_id": model_id},
        )

    async def unload(
        self,
        model_id: str,
        *,
        embedding: bool = False,
        timeout_s: float = 60.0,
    ) -> None:
        """尝试卸载模型释放显存。

        你的部署是 router 模式（--models-preset + --sleep-idle-seconds），
        llama.cpp router 会自动做 LRU/idle 管理，没有"强制卸载子进程"的
        API。这里尝试：

        1) Ollama 风格：带 keep_alive=0 的 chat/embed 请求 —— router 支持
           这个参数的话会立即把模型踢出；
        2) 兜底：slot-management /v1/unload（旧单进程 slot 模式）；
        3) 都失败就静默跳过（router 模式下由 sleep-idle-seconds 自动回收）。

        全部不可用时抛出 RuntimeError("router_mode_no_manual_unload") 让上层
        给前端友好提示。
        """
        alias = model_id.split("/")[-1].split(".")[0] if "/" in model_id else model_id

        # 路径 1：keep_alive=0 触发 router 立即踢出
        try:
            if embedding:
                payload = {"model": model_id, "input": [""], "keep_alive": 0}
                await self._request_json(
                    "POST", "/v1/embeddings", json_body=payload, timeout_s=min(timeout_s, 10.0)
                )
                return
            # chat：空 prompt + keep_alive=0
            payload = {
                "model": model_id,
                "messages": [{"role": "user", "content": ""}],
                "stream": False,
                "keep_alive": 0,
            }
            await self._request_json(
                "POST", "/v1/chat/completions", json_body=payload, timeout_s=min(timeout_s, 10.0)
            )
            logger.info(
                "llamacpp_unload_via_keep_alive_zero",
                extra={"event": "llamacpp_unload_via_keep_alive_zero", "model_id": model_id},
            )
            return
        except Exception as exc:  # noqa: BLE001
            # keep_alive 不被 router 支持 → 继续走其他路径
            logger.debug(
                "llamacpp_unload_keep_alive_zero_failed",
                extra={"event": "llamacpp_unload_keep_alive_zero_failed",
                       "model_id": model_id, "error": str(exc)[:200]},
            )

        # 路径 2：slot-management /v1/unload（旧单进程 slot 模式兜底）
        for path, body in [
            ("/v1/slot-management", {"action": "unload", "alias": alias}),
            ("/v1/unload", {"alias": alias}),
        ]:
            try:
                await self._request_json("POST", path, json_body=body, timeout_s=timeout_s)
                logger.info(
                    "llamacpp_unload_via_slot_api",
                    extra={"event": "llamacpp_unload_via_slot_api",
                           "model_id": model_id, "path": path},
                )
                return
            except Exception:  # noqa: BLE001
                continue

        # 全部不可用 → router 模式下无手动卸载 API
        raise RuntimeError(
            f"llama.cpp router 模式不支持手动卸载（model_id={model_id}，alias={alias}），"
            f"请等待 --sleep-idle-seconds 自动回收或调大 --models-memory-margin 触发 LRU 踢除"
        )
