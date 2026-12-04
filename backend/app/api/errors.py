"""统一错误体与异常处理（docs/04-接口/API.md §2.5）。"""

from __future__ import annotations

import json
import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger(__name__)

# 错误码 → HTTP 状态（docs/04-接口/API.md §2.5）
ERROR_STATUS: dict[str, int] = {
    "invalid_credentials": 401,
    "token_expired": 401,
    "token_invalid": 401,
    "unauthorized": 401,
    "api_key_invalid": 401,
    "api_key_expired": 401,
    "api_key_scope_forbidden": 403,
    "api_key_model_forbidden": 403,
    "api_key_agent_forbidden": 403,
    "api_key_workflow_forbidden": 403,
    "api_key_task_forbidden": 403,
    "api_key_tenant_forbidden": 403,
    "api_key_budget_exceeded": 429,
    "api_key_quota_exceeded": 429,
    "tool_timeout": 504,
    "tool_not_allowed": 403,
    "validation_error": 400,
    "not_found": 404,
    "conflict": 409,
    "model_not_registered": 404,
    "provider_in_use": 409,
    "model_in_use": 409,
    "idempotency_conflict": 409,
    "task_not_cancellable": 409,
    "task_not_deletable": 409,
    "run_not_resumable": 409,
    "rate_limited": 429,
    "internal_error": 500,
}

_ERROR_MESSAGES: dict[str, str] = {
    "invalid_credentials": "用户名或密码错误",
    "token_expired": "access token 过期",
    "token_invalid": "token 非法",
    "unauthorized": "未认证",
    "api_key_invalid": "API Key 无效或已吊销",
    "api_key_expired": "API Key 已过期",
    "api_key_scope_forbidden": "API Key 权限不足",
    "api_key_budget_exceeded": "API Key 预算已耗尽",
    "api_key_quota_exceeded": "API Key 请求额度或并发已达上限",
    "validation_error": "请求体校验失败",
    "not_found": "资源不存在",
    "conflict": "状态冲突",
    "model_not_registered": "模型未注册",
    "provider_in_use": "提供商下仍有注册模型",
    "model_in_use": "模型仍被角色锚点引用",
    "idempotency_conflict": "相同幂等键的请求体不一致",
    "task_not_cancellable": "任务不可取消",
    "task_not_deletable": "任务进行中，请先取消后再删除",
    "run_not_resumable": "Run 不可恢复（无 checkpoint）",
    "internal_error": "服务内部错误",
}


class ApiError(Exception):
    """业务异常：由统一处理器转换为契约错误体。"""

    def __init__(
        self,
        code: str,
        *,
        status_code: int | None = None,
        message: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        self.code = code
        self.status_code = status_code or ERROR_STATUS.get(code, 500)
        self.message = message or _ERROR_MESSAGES.get(code, "服务内部错误")
        self.details = details or {}
        super().__init__(self.message)


def _request_id(request: Request) -> str:
    return getattr(request.state, "request_id", "") or ""


def _error_body(code: str, message: str, request: Request, details: dict[str, Any] | None) -> dict:
    return {
        "error": {
            "code": code,
            "message": message,
            "request_id": _request_id(request),
            "details": details or {},
        }
    }


def register_exception_handlers(app: FastAPI) -> None:
    """注册统一错误处理（业务异常 / 校验失败 / HTTP 异常）。"""

    @app.exception_handler(ApiError)
    async def _api_error(request: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(
            _error_body(exc.code, exc.message, request, exc.details),
            status_code=exc.status_code,
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        # Pydantic v2 的 ctx 可能含 ValueError 等不可 JSON 序列化对象，统一降级为字符串
        errors = json.loads(json.dumps(exc.errors(), ensure_ascii=False, default=str))
        details = {"errors": errors}
        return JSONResponse(
            _error_body("validation_error", _ERROR_MESSAGES["validation_error"], request, details),
            status_code=400,
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = "not_found" if exc.status_code == 404 else "internal_error"
        message = _ERROR_MESSAGES.get(code, str(exc.detail))
        return JSONResponse(
            _error_body(code, message, request, {}),
            status_code=exc.status_code,
        )

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        logger.error(
            "unhandled_exception",
            extra={"event": "unhandled_exception", "error_type": type(exc).__name__},
            exc_info=exc,
        )
        return JSONResponse(
            _error_body("internal_error", _ERROR_MESSAGES["internal_error"], request, {}),
            status_code=500,
        )
