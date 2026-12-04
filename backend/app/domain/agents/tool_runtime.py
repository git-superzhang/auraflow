"""受控工具 Runtime：权限、网络目标、超时、大小、审计与迭代预算。

这里不把通用聊天改造成 Agent IDE；需要工具的后台 Agent 可显式启用。
Python 步骤仍不是安全沙箱，HTTP 工具也必须经过 network_guard。
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from app.api.errors import ApiError
from app.db import repo
from app.services.network_guard import validate_public_http_url

ToolHandler = Callable[[dict[str, Any], "ToolContext"], Awaitable[dict[str, Any]]]


@dataclass
class ToolBudget:
    max_iterations: int = 6
    max_model_calls: int = 12
    max_tokens: int = 200_000
    max_amount: float = 0.0  # 0 表示未配置金额上限；管理员应按模型价格设置。
    max_duration_s: float = 600.0


@dataclass
class ToolContext:
    run_id: str | None = None
    task_id: str | None = None
    api_key_id: str | None = None
    allowed_tools: set[str] = field(default_factory=set)
    allow_private_network: bool = False
    audit: list[dict[str, Any]] = field(default_factory=list)


class ToolRegistry:
    def __init__(self) -> None:
        self._handlers: dict[str, ToolHandler] = {}
        self._schemas: dict[str, dict[str, Any]] = {}

    def register(self, name: str, handler: ToolHandler, parameters: dict[str, Any]) -> None:
        self._handlers[name] = handler
        self._schemas[name] = {
            "type": "function",
            "function": {
                "name": name,
                "description": parameters.pop("description", ""),
                "parameters": parameters,
            },
        }

    def schemas(self, allowed: set[str] | None = None) -> list[dict[str, Any]]:
        return [
            schema for name, schema in self._schemas.items()
            if allowed is None or name in allowed
        ]

    async def execute(self, name: str, arguments: str | dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
        started = time.monotonic()
        args: Any = None
        status = "failed"
        if name not in self._handlers:
            self._append_audit(name, ctx, started, args, status)
            raise ApiError("validation_error", message=f"未注册工具: {name}")
        if name not in ctx.allowed_tools:
            self._append_audit(name, ctx, started, args, status)
            raise ApiError("tool_not_allowed", status_code=403, message=f"工具未授权: {name}")
        try:
            args = json.loads(arguments) if isinstance(arguments, str) else arguments
            if not isinstance(args, dict):
                raise ValueError("arguments 必须是 JSON object")
        except (json.JSONDecodeError, ValueError) as exc:
            self._append_audit(name, ctx, started, args, status)
            raise ApiError("validation_error", message="工具参数不是合法 JSON object") from exc

        try:
            result = await asyncio.wait_for(self._handlers[name](args, ctx), timeout=30.0)
            if len(json.dumps(result, ensure_ascii=False).encode("utf-8")) > 1_000_000:
                raise ApiError("validation_error", message="工具结果超过 1MB")
            status = "succeeded"
            return result
        except TimeoutError as exc:
            status = "timeout"
            raise ApiError("tool_timeout", status_code=504, message=f"工具 {name} 超时") from exc
        except Exception as exc:
            status = "failed"
            raise
        finally:
            self._append_audit(name, ctx, started, args, status)

    @staticmethod
    def _append_audit(
        name: str, ctx: ToolContext, started: float, args: Any, status: str
    ) -> None:
        ctx.audit.append({
            "tool": name,
            "status": status,
            "duration_ms": int((time.monotonic() - started) * 1000),
            "run_id": ctx.run_id,
            "task_id": ctx.task_id,
            "api_key_id": ctx.api_key_id,
            # 参数可能含敏感内容，只记录键名，不记录完整值。
            "argument_keys": sorted(args.keys()) if isinstance(args, dict) else [],
        })


async def http_tool(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    import httpx

    url = str(args.get("url") or "")
    validate_public_http_url(url, allow_private=ctx.allow_private_network)
    method = str(args.get("method") or "GET").upper()
    if method not in {"GET", "POST"}:
        raise ApiError("validation_error", message="HTTP 工具仅允许 GET/POST")
    async with httpx.AsyncClient(follow_redirects=False, timeout=10.0) as client:
        response = await client.request(
            method,
            url,
            json=args.get("body") if method == "POST" else None,
            content=None if method == "POST" else args.get("body"),
        )
        raw = response.content[:1_000_000]
    return {
        "status_code": response.status_code,
        "body": raw.decode("utf-8", errors="replace"),
        "truncated": len(response.content) > len(raw),
    }


async def knowledge_search_tool(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    """知识库检索工具（只读），复用 KnowledgeService。"""
    from app.services.knowledge import KnowledgeService

    query = str(args.get("query") or "").strip()
    if not query:
        raise ApiError("validation_error", message="query 不能为空")
    top_k = int(args.get("top_k") or 5)
    top_k = max(1, min(top_k, 20))  # 上限 20

    svc = KnowledgeService()
    hits = await svc.search(query, top_k=top_k)
    return {
        "query": query,
        "hits": [
            {
                "text": hit.text[:2000],
                "score": round(hit.score, 4),
                "source": getattr(hit, "source", ""),
                "doc_id": getattr(hit, "doc_id", ""),
            }
            for hit in hits
        ],
        "count": len(hits),
    }


async def web_search_tool(args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    """SearXNG 联网搜索工具（只读）。"""
    from app.infra.search import SearXNGClient

    query = str(args.get("query") or "").strip()
    if not query:
        raise ApiError("validation_error", message="query 不能为空")
    max_results = int(args.get("max_results") or 5)
    max_results = max(1, min(max_results, 10))  # 上限 10

    client = SearXNGClient()
    results = await client.search(query, max_results=max_results)
    return {
        "query": query,
        "results": [
            {
                "title": r.get("title", ""),
                "url": r.get("url", ""),
                "content": (r.get("content") or "")[:1500],
            }
            for r in results
        ],
        "count": len(results),
    }


# 工具 schema 常量（供 ToolChat Agent 注册时使用）
HTTP_TOOL_SCHEMA = {
    "type": "object",
    "description": "发起 GET/POST HTTP 请求；默认阻断私网与保留地址",
    "properties": {
        "url": {"type": "string", "description": "请求 URL（必须是公网）"},
        "method": {"type": "string", "enum": ["GET", "POST"], "default": "GET"},
        "body": {"type": ["object", "string", "null"]},
    },
    "required": ["url"],
    "additionalProperties": False,
}

KNOWLEDGE_SEARCH_SCHEMA = {
    "type": "object",
    "description": "在本地知识库中检索相关片段（只读）",
    "properties": {
        "query": {"type": "string", "description": "搜索查询"},
        "top_k": {"type": "integer", "default": 5, "minimum": 1, "maximum": 20},
    },
    "required": ["query"],
    "additionalProperties": False,
}

WEB_SEARCH_SCHEMA = {
    "type": "object",
    "description": "通过 SearXNG 联网搜索（只读）",
    "properties": {
        "query": {"type": "string", "description": "搜索查询"},
        "max_results": {"type": "integer", "default": 5, "minimum": 1, "maximum": 10},
    },
    "required": ["query"],
    "additionalProperties": False,
}


async def run_tool_agent(
    gateway: Any,
    model: str,
    messages: list[Any],
    registry: ToolRegistry,
    ctx: ToolContext,
    *,
    budget: ToolBudget | None = None,
    options: dict[str, Any] | None = None,
) -> tuple[str, list[Any], dict[str, Any]]:
    """执行受控多轮工具循环，返回最终文本、消息历史和累计 usage。

    只有显式传入 tools 的 Agent 使用；不改变普通聊天/搜索 Agent 的行为。
    """
    from app.infra.model_types import Message

    budget = budget or ToolBudget()
    started = time.monotonic()
    iterations = 0
    calls = 0
    tokens = 0
    amount = 0.0
    total_prompt = 0
    total_completion = 0
    allowed = set(ctx.allowed_tools)
    tool_options = dict(options or {})
    tool_options["tools"] = registry.schemas(allowed)
    if budget.max_tokens > 0:
        tool_options["max_tokens"] = min(
            int(tool_options.get("max_tokens") or budget.max_tokens),
            max(budget.max_tokens - tokens, 1),
        )

    while True:
        reason = budget_exceeded(
            budget, iterations=iterations, calls=calls, tokens=tokens,
            amount=amount, elapsed_s=time.monotonic() - started,
        )
        if reason:
            raise ApiError("agent_budget_exceeded", status_code=429, message=f"Agent 预算终止: {reason}")
        if budget.max_tokens > 0:
            tool_options["max_tokens"] = max(budget.max_tokens - tokens, 1)
        output = await gateway.complete(model, messages, options_override=tool_options)
        calls += 1
        iterations += 1
        prompt = int(getattr(output, "prompt_tokens", 0) or 0)
        completion = int(getattr(output, "completion_tokens", 0) or 0)
        total_prompt += prompt
        total_completion += completion
        tokens += prompt + completion
        amount = await _actual_call_amount(ctx, fallback=amount)
        reason = budget_exceeded(
            budget, iterations=iterations, calls=calls, tokens=tokens,
            amount=amount, elapsed_s=time.monotonic() - started,
        )
        if reason:
            # 已产生的模型结果不能继续触发工具副作用或下一轮调用。
            raise ApiError("agent_budget_exceeded", status_code=429, message=f"Agent 预算终止: {reason}")

        if not output.tool_calls:
            return output.text, messages, {
                "prompt_tokens": total_prompt,
                "completion_tokens": total_completion,
                "iterations": iterations,
                "model_calls": calls,
                "tokens": tokens,
                "amount": amount,
                "tool_calls": len(ctx.audit),
            }

        assistant = Message(role="assistant", content=output.text or "", tool_calls=output.tool_calls)
        messages.append(assistant)
        for call in output.tool_calls:
            result = await registry.execute(call.function.name, call.function.arguments, ctx)
            messages.append(Message(
                role="tool",
                content=json.dumps(result, ensure_ascii=False),
                tool_call_id=call.id,
            ))


async def _actual_call_amount(ctx: ToolContext, *, fallback: float) -> float:
    """从实际成功模型日志累计金额；测试假网关无日志时保留已有估算值。"""
    if not ctx.run_id:
        return fallback
    try:
        from sqlalchemy import func, select

        from app.db.models import ModelCallLog
        from app.db.session import get_session_factory

        async with get_session_factory()() as session:
            result = await session.execute(
                select(func.coalesce(func.sum(ModelCallLog.cost_amount), 0.0)).where(
                    ModelCallLog.run_id == ctx.run_id,
                    ModelCallLog.status == "ok",
                )
            )
            return float(result.scalar_one() or 0.0)
    except Exception:  # noqa: BLE001 - 金额监控故障不应改变工具执行结果
        return fallback


def budget_exceeded(budget: ToolBudget, *, iterations: int, calls: int, tokens: int, amount: float, elapsed_s: float) -> str | None:
    if iterations >= budget.max_iterations:
        return "max_iterations"
    if calls >= budget.max_model_calls:
        return "max_model_calls"
    if budget.max_tokens > 0 and tokens >= budget.max_tokens:
        return "max_tokens"
    if budget.max_amount > 0 and amount >= budget.max_amount:
        return "max_amount"
    if elapsed_s >= budget.max_duration_s:
        return "max_duration"
    return None
