"""Chat 推理选项归一化与调用日志序列化。

从 ModelGateway 提取的纯函数：不接触 Lane、DB 或 Provider，
便于单独验证请求覆盖、上下文上限和日志字段。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from app.infra.providers.base import ChatOptions


def build_chat_options(model: Any, override: Mapping[str, Any] | None) -> ChatOptions:
    values = dict(override or {})
    max_tokens = values.get("max_tokens", values.get("num_predict", model.max_tokens))
    num_ctx = values.get("num_ctx", model.context)
    if num_ctx and model.context:
        num_ctx = min(int(num_ctx), int(model.context))

    extra_body: dict[str, Any] | None = None
    provider_extra = getattr(model, "provider_extra", None)
    if provider_extra:
        extra_body = dict(provider_extra)
    override_extra = values.get("extra_body")
    if isinstance(override_extra, dict):
        extra_body = dict(extra_body or {})
        extra_body.update(override_extra)

    return ChatOptions(
        temperature=float(values.get("temperature", model.temperature or 0.3)),
        max_tokens=int(max_tokens) if max_tokens else None,
        num_ctx=int(num_ctx) if num_ctx else None,
        keep_alive=model.keep_alive,
        top_p=float(values["top_p"]) if values.get("top_p") is not None else None,
        top_k=int(values["top_k"]) if values.get("top_k") is not None else None,
        stop=list(values["stop"]) if values.get("stop") else None,
        response_format=(
            values.get("response_format")
            if isinstance(values.get("response_format"), dict)
            else None
        ),
        tools=values.get("tools") if isinstance(values.get("tools"), list) else None,
        tool_choice=values.get("tool_choice"),
        extra_body=extra_body,
    )


def chat_options_json(opt: ChatOptions) -> str:
    payload: dict[str, Any] = {}
    for name in ("temperature", "max_tokens", "num_ctx", "keep_alive", "top_p", "top_k", "stop"):
        value = getattr(opt, name)
        if value is not None:
            payload[name] = value
    if opt.extra_body:
        payload["extra_body"] = opt.extra_body
    return json.dumps(payload, default=str)
