"""运行时配置（通用对话可调的模型 / 搜索参数）。

设计：`RuntimeSettings` 持有一份内存快照，启动时从 app_settings 表加载；
Agent / Service 在运行时同步读取，因此改动无需重启即可生效。写入时持久化到
app_settings，并刷新内存快照；`reset()` 删除持久化记录并恢复 properties 默认值。
"""

from __future__ import annotations

import json
import logging

from app.config import Config, get_config
from app.db import repo
from app.schemas.settings import (
    AnchorBinding,
    ModelSettings,
    RouterSettings,
    RuntimeSettingsPayload,
    SearchSettings,
)

logger = logging.getLogger(__name__)

_SETTINGS_KEY = "runtime"


def _binding(value: str) -> AnchorBinding:
    return AnchorBinding(primary=value, fallback=[])


def _defaults(cfg: Config) -> RuntimeSettingsPayload:
    """从 properties / Config 推导默认值。

    reasoning / embedding / decision 三个核心锚点不硬编码默认值 —— 未配置就不能用，
    让用户自己在 Settings 角色锚点绑定里配置。chat / general / fast 保留默认值是
    因为对话窗口需要至少一个可用模型才能跑起来。
    """
    fast = cfg.get("anchor.fast", "minicpm-think") or "minicpm-think"
    general = cfg.get("anchor.general", "qwen3-4b") or "qwen3-4b"
    # 对话窗口统一模型：不再区分快/通用
    chat = cfg.get("anchor.chat", general) or general
    # 以下三个核心锚点不硬编码默认值，用户自己配置
    reasoning = cfg.get("anchor.reasoning", "") or ""
    embedding = cfg.get("anchor.embedding.default", "") or ""
    decision = cfg.get("anchor.decision", "") or ""
    cloud = cfg.get("anchor.cloud", "") or ""
    return RuntimeSettingsPayload(
        model=ModelSettings(
            chat=_binding(chat),
            fast=_binding(fast),
            general=_binding(general),
            reasoning=_binding(reasoning),
            embedding=embedding,
            decision=decision,
            cloud=cloud,
            temperature=cfg.get_float("chat.temperature", 0.3),
            top_p=cfg.get_float("chat.top_p", 0.9),
            top_k=cfg.get_int("chat.top_k", 40),
            num_ctx=cfg.get_int("chat.num_ctx", 8192),
        ),
        search=SearchSettings(
            max_results=cfg.get_int("search.max_results", 3),
            fetch_max_pages=cfg.get_int("search.fetch_max_pages", 5),
            fetch_concurrency=cfg.get_int("search.fetch_concurrency", 3),
            fetch_timeout_s=cfg.get_float("search.fetch_timeout_s", 10.0),
            clean_max_chars_per_page=cfg.get_int("search.clean.max_chars_per_page", 2500),
            clean_min_chars_per_page=cfg.get_int("search.clean.min_chars_per_page", 1500),
            clean_total_context_max=cfg.get_int("search.clean.total_context_max", 4000),
            chunk_size=cfg.get_int("search.chunk.size", 450),
            chunk_overlap=cfg.get_int("search.chunk.overlap", 75),
            retrieval_top_k=cfg.get_int("search.retrieval.top_k", 2),
            retrieval_min_score=cfg.get_float("search.retrieval.min_score", 0.35),
            max_rounds=cfg.get_int("search.max_rounds", 1),
        ),
        router=RouterSettings(
            fallback_enabled=cfg.get_bool("router.fallback.enabled", True),
            fallback_threshold=cfg.get_float("router.fallback.threshold", 0.5),
            fallback_timeout_s=cfg.get_float("router.fallback.timeout_s", 120.0),
        ),
    )


class RuntimeSettings:
    """线程内运行时配置单例（单进程部署）。"""

    def __init__(self, cfg: Config | None = None) -> None:
        self._cfg = cfg or get_config()
        self._payload = _defaults(self._cfg)
        # 同步清理 DB 里旧数据的废弃 router 锚点（异步 load 时再兜底 pop 一次）
        # 这里只做安全兜底：不查 DB，靠 pydantic extra="ignore" + async load 双保险

    # ---- 访问 ----

    @property
    def payload(self) -> RuntimeSettingsPayload:
        return self._payload

    @property
    def model(self) -> ModelSettings:
        return self._payload.model

    @property
    def search(self) -> SearchSettings:
        return self._payload.search

    @property
    def router(self) -> RouterSettings:
        return self._payload.router

    def defaults(self) -> RuntimeSettingsPayload:
        return _defaults(self._cfg)

    def inference_options(self) -> dict[str, float | int]:
        """通用对话推理参数（temperature / top_p / top_k / num_ctx）。"""
        m = self._payload.model
        return {
            "temperature": m.temperature,
            "top_p": m.top_p,
            "top_k": m.top_k,
            "num_ctx": m.num_ctx,
        }

    # ---- 持久化 ----

    async def load(self) -> None:
        """启动时从 app_settings 读取；表缺失或解析失败时保持默认。"""
        try:
            raw = await repo.get_app_setting(_SETTINGS_KEY)
        except Exception as exc:  # 表未迁移时不阻断启动
            logger.warning(
                "runtime_settings_load_failed",
                extra={"event": "runtime_settings_load_failed", "error_type": type(exc).__name__},
            )
            return
        if not raw:
            # 新库/已重置：回到 properties 默认值，避免残留上一次进程内快照
            self._payload = _defaults(self._cfg)
            return
        try:
            data = json.loads(raw)
            # 兼容旧存量结构：补齐新角色锚点
            model = data.get("model") if isinstance(data, dict) else None
            if isinstance(model, dict):
                general = model.get("general")
                fast = model.get("fast")
                # chat 字段缺失时用 general（对话窗口统一模型）
                model.setdefault("chat", general or fast)
                # router 锚点已废弃 → 删除（pydantic extra="ignore" 也会忽略它，但提前删掉更干净）
                model.pop("router", None)
            self._payload = RuntimeSettingsPayload.model_validate(data)
        except Exception as exc:  # 旧格式/损坏数据回退默认
            logger.warning(
                "runtime_settings_parse_failed",
                extra={"event": "runtime_settings_parse_failed", "error_type": type(exc).__name__},
            )

    async def save(self, payload: RuntimeSettingsPayload) -> RuntimeSettingsPayload:
        """校验并持久化，成功后刷新内存快照。"""
        self._payload = payload
        await repo.upsert_app_setting(
            _SETTINGS_KEY, json.dumps(payload.model_dump(), ensure_ascii=False)
        )
        return self._payload

    async def reset(self) -> RuntimeSettingsPayload:
        """删除持久化记录并恢复 properties 默认值。"""
        self._payload = _defaults(self._cfg)
        await repo.delete_app_setting(_SETTINGS_KEY)
        return self._payload


_runtime: RuntimeSettings | None = None


def get_runtime_settings() -> RuntimeSettings:
    """获取运行时配置单例。"""
    global _runtime
    if _runtime is None:
        _runtime = RuntimeSettings()
    return _runtime


def reset_runtime_settings() -> None:
    """重置单例（测试用）。"""
    global _runtime
    _runtime = None
