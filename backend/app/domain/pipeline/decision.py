"""通用对话的联网判定：简易前置规则 → 公共路由模块。

- 前置规则只处理显式模式、空输入与少量高确定意图，命中即短路；
- 其余输入统一交给公共路由服务 `RouterService`（task=general_chat），
  由向量层 / d1router / 生成式兜底完成判定；
- 本服务只把路由返回的 intent 映射为 need_search，不内嵌任何模型调用。
"""

from __future__ import annotations

import logging
import re

from app.infra.router_service import RouterService
from app.schemas.router import IntentLabel, RouterDecision

logger = logging.getLogger(__name__)

DEFAULT_TASK = "general_chat"

# 简易前置规则：只做高确定、低歧义的短路，复杂判定一律交给公共路由
_PRERULES: tuple[tuple[IntentLabel, re.Pattern[str]], ...] = (
    (
        IntentLabel.SEARCH,
        re.compile(
            r"搜索|搜一下|查一下|查查|联网|最新|实时|天气|汇率|股价|新闻|热点|"
            r"今天|现在|刚刚|本周|油价|金价",
            re.IGNORECASE,
        ),
    ),
    (
        IntentLabel.TRANSLATE,
        re.compile(r"翻译成|翻译|translate", re.IGNORECASE),
    ),
    (
        IntentLabel.REWRITE,
        re.compile(r"改写|润色|重写|rewrite", re.IGNORECASE),
    ),
    (
        IntentLabel.MATH,
        re.compile(r"求解|计算|算一下|积分|导数|方程|化简"),
    ),
    (
        IntentLabel.LOGIC,
        re.compile(r"证明|推演|推理|归纳"),
    ),
    (
        IntentLabel.CHAT,
        re.compile(r"你是谁|你叫什么|你是什么|你能做什么|你会什么|介绍一下你自己|^你好|谢谢|再见"),
    ),
)


class SearchDecisionService:
    """前置规则 + 公共路由的薄适配层。

    只持有注入进来的 RouterService，绝不自行构造：
    全局唯一的路由入口才能保证向量层 / 黑名单 / d1router / 生成式兜底是同一条链。
    """

    def __init__(self, router: RouterService) -> None:
        self.router = router

    async def decide(
        self,
        query: str,
        *,
        search_mode: str = "auto",
        force_search: bool = False,
    ) -> RouterDecision:
        text = (query or "").strip()

        if force_search or search_mode == "force_search":
            return RouterDecision(
                need_search=True,
                label=IntentLabel.SEARCH,
                confidence=1.0,
                reason="force_search",
                rewritten_queries=[text] if text else [],
            )

        if search_mode == "none":
            return RouterDecision(
                need_search=False,
                label=IntentLabel.CHAT,
                confidence=1.0,
                reason="search_mode_none",
            )

        if not text:
            return RouterDecision(
                need_search=False,
                label=IntentLabel.CHAT,
                confidence=1.0,
                reason="empty_query",
            )

        if len(text) >= 1500:
            return RouterDecision(
                need_search=False,
                label=IntentLabel.SUMMARIZE,
                confidence=1.0,
                reason="hard_rule_long_text_summarize",
            )

        for label, pattern in _PRERULES:
            if pattern.search(text):
                return RouterDecision(
                    need_search=label is IntentLabel.SEARCH,
                    label=label,
                    confidence=1.0,
                    reason=(
                        "hard_rule_must_search"
                        if label is IntentLabel.SEARCH
                        else "hard_rule_must_not_search"
                    ),
                    rewritten_queries=[text] if label is IntentLabel.SEARCH else [],
                )

        try:
            result = await self.router.route(text, task=DEFAULT_TASK)
            label = IntentLabel(result.intent)
        except Exception as exc:  # noqa: BLE001 - 路由异常不阻断对话，降级为 chat
            logger.warning(
                "chat_router_failed",
                extra={"event": "chat_router_failed", "error_type": type(exc).__name__},
            )
            return RouterDecision(
                need_search=False,
                label=IntentLabel.CHAT,
                confidence=0.0,
                reason="router_failed",
            )

        if result.fallback:
            return RouterDecision(
                need_search=False,
                label=IntentLabel.CHAT,
                confidence=0.0,
                reason="router_fallback",
            )

        reason = (
            f"router:generative:{label.value}"
            if result.source == "generative"
            else f"router:{label.value}"
        )
        return RouterDecision(
            need_search=label is IntentLabel.SEARCH,
            label=label,
            confidence=result.confidence,
            reason=reason,
            rewritten_queries=[text] if label is IntentLabel.SEARCH else [],
        )
