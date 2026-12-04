"""公共 /v1 的 OpenAI 风格错误响应与请求上下文辅助。"""

from __future__ import annotations

import uuid

from fastapi import Request
from fastapi.responses import JSONResponse

from app.api.errors import ApiError
from app.infra.gateway.context import CallContext, CallSource, Priority, use_call_context
from app.services.api_keys import ApiKeyPrincipal


def request_id(request: Request) -> str:
    return getattr(request.state, "request_id", "") or uuid.uuid4().hex


def openai_error(
    message: str,
    *,
    code: str,
    status_code: int,
    req_id: str,
    error_type: str = "invalid_request_error",
) -> JSONResponse:
    return JSONResponse(
        {
            "error": {
                "message": message,
                "type": error_type,
                "code": code,
                "request_id": req_id,
            }
        },
        status_code=status_code,
        headers={"X-AuraFlow-Request-Id": req_id},
    )


def error_from_api(exc: ApiError, req_id: str) -> JSONResponse:
    status = exc.status_code
    error_type = "rate_limit_error" if status == 429 else "authentication_error" if status in {401, 403} else "invalid_request_error"
    return openai_error(
        exc.message,
        code=exc.code,
        status_code=status,
        req_id=req_id,
        error_type=error_type,
    )


def call_context(request: Request, principal: ApiKeyPrincipal, source: str = CallSource.PUBLIC) -> CallContext:
    return CallContext(
        call_id=uuid.uuid4().hex,
        source=source,
        priority=Priority.API,
        request_id=request_id(request),
        api_key_id=principal.id,
        subject=principal.subject or principal.name,
    )


__all__ = ["call_context", "error_from_api", "openai_error", "request_id", "use_call_context"]
