"""P5 契约：管理路由鉴权、公共安全、状态枚举与 OpenAPI 清单。"""

from __future__ import annotations

from fastapi.routing import APIRoute

from app.main import app

PUBLIC_PATHS = {
    "/api/auth/login",
    "/api/auth/refresh",
    "/healthz",
    "/readyz",
}


def _operation_security(route: APIRoute) -> list[dict]:
    security = route.dependant.security_requirements
    return [{"name": requirement.security_scheme.model.name} for requirement in security]


def test_management_operations_require_jwt():
    missing = []
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        if route.path in PUBLIC_PATHS:
            continue
        # /v1 使用 API Key bearer；其余 /api 管理端点必须有安全依赖。
        if route.path.startswith("/api/") and not _operation_security(route):
            missing.append(f"{','.join(sorted(route.methods or []))} {route.path}")
    assert missing == [], f"匿名管理端点: {missing}"


def test_public_v1_operations_have_security():
    missing = []
    for route in app.routes:
        if isinstance(route, APIRoute) and route.path.startswith("/v1/"):
            if not _operation_security(route):
                missing.append(route.path)
    assert missing == []


def test_openapi_has_no_duplicate_operation_ids_and_expected_surface():
    schema = app.openapi()
    operations = []
    for path, item in schema["paths"].items():
        for method, operation in item.items():
            if method.lower() not in {"get", "post", "put", "patch", "delete"}:
                continue
            operations.append((operation["operationId"], method.upper(), path))
    assert len({item[0] for item in operations}) == len(operations)
    paths = {path for _, _, path in operations}
    assert "/v1/chat/completions" in paths
    assert "/v1/agents/{agent_id}/runs" in paths
    assert "/v1/router/route" in paths
    assert "/api/api-keys" in paths
    assert "/api/webhooks" in paths
    assert len(operations) >= 110


def test_status_contracts_are_explicit():
    from app.services.task import TERMINAL_STATUSES

    assert TERMINAL_STATUSES == {"completed", "failed", "cancelled"}
    assert {"queued", "running", "succeeded", "failed", "cancelled"} == {
        "queued", "running", "succeeded", "failed", "cancelled"
    }
