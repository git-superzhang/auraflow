"""纯意图识别路由（Ollama systemone `/v1/systemone` + 通用 chat fallback）。

只判断用户输入属于哪个意图，不做联网与否等业务决策；调用方根据返回的
`intent` 自行决定后续链路。所有失败统一返回安全默认值，不中断调用方。

设计：决策模型名与 Provider base_url 由调用方注入，不做任何硬编码。
- Provider 支持 Ollama `/v1/systemone`（d1router 协议）走原生端点，
- 否则降级到 `/v1/chat/completions`（任何 Provider 上的任何模型都能做决策）。
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

import httpx

logger = logging.getLogger(__name__)

_KEEP_ALIVE = "30m"

# 内置八类标签与文案；task 可通过 label_descriptions 自定义扩展
INTENT_CRITERIA: dict[str, str] = {
    "chat": "闲聊、打招呼、自我介绍、常识解释",
    "translate": "把文字从一种语言换成另一种",
    "rewrite": "改写润色已有文字，不改原意",
    "summarize": "把长文本压缩成要点",
    "math": "数学计算、算术、数值求解",
    "logic": "逻辑推理、三段论、真假判断",
    "code": "写代码、读代码、调试程序",
    "search": "检索外部信息：价格、天气、新闻、时间、最新版本、文档查询",
}

# 默认安全 fallback —— 通用默认 chat；task 未配置 fallback_label 时使用
_SAFE_FALLBACK_LABEL = "chat"


def safe_default(fallback_label: str | None = None) -> dict[str, Any]:
    """构造安全默认值；fallback_label 为 None 时用内置 chat。"""
    return {
        "intent": fallback_label or _SAFE_FALLBACK_LABEL,
        "confidence": 0.0,
        "probabilities": {},
        "fallback": True,
    }


# 向后兼容别名（旧代码直接引用 _SAFE_DEFAULT）
_SAFE_DEFAULT = safe_default()


def build_criteria(label_set: list[str] | None, descriptions: dict[str, str] | None = None) -> dict[str, str]:
    """构建 criteria dict：先内置，再按 task 扩展/覆盖。

    label_set 限定了 task 允许的标签范围；descriptions 提供 task 自定义文案。
    都为 None 时返回完整内置 INTENT_CRITERIA。
    """
    base = dict(INTENT_CRITERIA)
    if descriptions:
        base.update(descriptions)
    if label_set:
        result = {}
        for label in label_set:
            result[label] = base.get(label, f"自定义标签：{label}")
        return result
    return base


def build_chat_prompt(criteria: dict[str, str]) -> str:
    """根据 criteria dict 生成 chat fallback 的 system prompt。"""
    return (
        "你是意图分类器，只做分类，不回答用户问题。\n"
        "只输出一个 JSON 对象：{\"intent\": \"<类别>\", \"confidence\": 0.0~1.0, \"probabilities\": {每个类别: 概率}}，不要解释。\n"
        "类别与含义："
        + "；".join(f"{key}={text}" for key, text in criteria.items())
    )


def _parse_result(
    raw_choice: str | dict, *, path: str, allowed_labels: set[str] | None = None
) -> dict[str, Any] | None:
    """把原始 choice / chat JSON 文本解析成统一 result 结构。

    systemone 直接返回 structured dict；chat fallback 先从 content 里拿 JSON。
    allowed_labels 限定允许的 intent 范围；None 时接受任何 intent。
    返回 None 代表不可解析 → 让调用方继续降级。
    """
    try:
        if path == "systemone":
            if isinstance(raw_choice, dict):
                intent = str(raw_choice["choice"])
                confidence = float(raw_choice["confidence"])
                probabilities = {
                    str(k): float(v) for k, v in dict(raw_choice.get("probabilities", {})).items()
                }
            else:
                return None
        else:  # chat
            parsed = json.loads(raw_choice)
            intent = str(parsed["intent"])
            confidence = float(parsed.get("confidence", 0.0))
            probabilities_raw = parsed.get("probabilities") or {}
            probabilities = {str(k): float(v) for k, v in dict(probabilities_raw).items()}
        if allowed_labels is not None and intent not in allowed_labels:
            return None
        if not 0.0 <= confidence <= 1.0:
            return None
        if not probabilities:
            probabilities = {intent: confidence}
        return {
            "intent": intent,
            "confidence": confidence,
            "probabilities": probabilities,
            "fallback": False,
        }
    except Exception:  # noqa: BLE001 - 解析失败 → 让调用方降级
        return None


def route(
    state: str,
    *,
    model: str,
    base_url: str,
    api_key: str | None = None,
    timeout: int = 120,
    trace: list[dict[str, Any]] | None = None,
    labels: dict[str, str] | None = None,
    fallback_label: str | None = None,
) -> dict[str, Any]:
    """识别用户输入意图（同步兼容入口，保留旧签名）。

    返回 {"intent": str, "confidence": float, "probabilities": dict, "fallback": bool}。
    任何失败（超时、连接错误、HTTP >= 400、answers 缺字段）都返回安全默认值。

    优先尝试 Ollama `/v1/systemone` 原生端点，404/405 时自动降级到 `/v1/chat/completions`。
    labels 自定义标签与文案；fallback_label 指定失败时的安全默认标签。
    """
    criteria = labels or dict(INTENT_CRITERIA)
    chat_prompt = build_chat_prompt(criteria)
    started = time.perf_counter()
    step: dict[str, Any] = {
        "stage": "decision",
        "model": model,
        "provider": base_url,
    }
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    result: dict[str, Any] = safe_default(fallback_label)
    step["status"] = "error"

    try:
        with httpx.Client(base_url=base_url, timeout=timeout, headers=headers) as client:
            # ---- 1) 优先 Ollama systemone 原生端点 ----
            try:
                systemone_payload = {
                    "model": model,
                    "state": state,
                    "questions": {
                        "intent": {
                            "type": "choice",
                            "instructions": "判断用户输入的意图类别",
                            "criteria": dict(criteria),
                        }
                    },
                    "keep_alive": _KEEP_ALIVE,
                }
                step["endpoint"] = "/v1/systemone"
                step["request"] = systemone_payload
                resp = client.post("/v1/systemone", json=systemone_payload)
                step["http_status"] = resp.status_code
                if resp.status_code in (404, 405):
                    raise RuntimeError("systemone_not_available")
                data = resp.json()
                step["response"] = data
                choice = data["answers"]["intent"]
                parsed = _parse_result(choice, path="systemone", allowed_labels=set(criteria))
                if parsed is not None:
                    result = parsed
                    step["status"] = "ok"
                    step["path"] = "systemone"
                    logger.info(
                        "intent_routed %s",
                        json.dumps(result, ensure_ascii=False),
                        extra={
                            "event": "intent_routed",
                            "model": model,
                            "path": "systemone",
                        },
                    )
                    return result
                # systemone 端点有但返回格式异常 → 继续降级 chat
                logger.info(
                    "intent_systemone_response_invalid fallback_to_chat",
                    extra={"event": "intent_systemone_invalid", "model": model},
                )
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code not in (404, 405):
                    logger.warning(
                        "intent_systemone_http_error %d",
                        exc.response.status_code,
                        extra={"event": "intent_systemone_http_error", "model": model},
                    )
                # 降级 chat
            except RuntimeError:
                # systemone_not_available → 降级 chat
                pass
            except Exception as exc:  # noqa: BLE001 - 网络错误等，降级 chat
                logger.info(
                    "intent_systemone_failed %s fallback_to_chat",
                    type(exc).__name__,
                    extra={"event": "intent_systemone_failed", "model": model},
                )

            # ---- 2) chat fallback：任何 Provider 都能做决策 ----
            try:
                chat_payload = {
                    "model": model,
                    "messages": [
                        {"role": "system", "content": chat_prompt},
                        {"role": "user", "content": state},
                    ],
                    "stream": False,
                    "keep_alive": _KEEP_ALIVE,
                }
                step["endpoint"] = "/v1/chat/completions"
                step["request"] = chat_payload
                chat_resp = client.post("/v1/chat/completions", json=chat_payload)
                step["http_status"] = chat_resp.status_code
                if chat_resp.status_code >= 400:
                    raise RuntimeError(f"chat HTTP {chat_resp.status_code}")
                chat_data = chat_resp.json()
                step["response"] = chat_data
                text = str(chat_data["choices"][0]["message"]["content"])
                parsed = _parse_result(text, path="chat", allowed_labels=set(criteria))
                if parsed is not None:
                    result = parsed
                    step["status"] = "ok"
                    step["path"] = "chat_fallback"
                    logger.info(
                        "intent_routed %s",
                        json.dumps(result, ensure_ascii=False),
                        extra={
                            "event": "intent_routed",
                            "model": model,
                            "path": "chat_fallback",
                        },
                    )
                    return result
                # chat 返回也解析不了 → 安全默认值
                logger.warning(
                    "intent_chat_fallback_parse_failed",
                    extra={"event": "intent_chat_parse_failed", "model": model},
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "intent_chat_failed %s",
                    f"{type(exc).__name__}: {exc}",
                    extra={"event": "intent_chat_failed", "model": model},
                )
    finally:
        step["elapsed_ms"] = int((time.perf_counter() - started) * 1000)
        if trace is not None:
            trace.append(step)

    return result
