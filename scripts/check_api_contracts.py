#!/usr/bin/env python3
"""校验 AuraFlow 路由鉴权、OpenAPI 清单与文档中的 API 路径/本地链接。

用法（在仓库根目录或 backend 目录均可）：
    python scripts/check_api_contracts.py
    python scripts/check_api_contracts.py --format json
    python scripts/check_api_contracts.py --write-inventory /tmp/api-inventory.json

只读取应用 OpenAPI 和文档，不启动 lifespan、不连接数据库或外部服务。
清单由当前代码生成，不在仓库中维护易过期的操作总数。
"""

from __future__ import annotations

import argparse
import importlib
import json
import re
import sys
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

from fastapi.routing import APIRoute

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
PUBLIC_PATHS = {
    "/healthz",
    "/readyz",
    "/api/auth/login",
    "/api/auth/refresh",
}
DOC_PATH = ROOT / "docs" / "04-接口" / "API.md"
DOC_TABLE_ROW = re.compile(
    r"^\|\s*(GET|POST|PUT|PATCH|DELETE)\s*\|\s*`([^`]+)`\s*\|",
    re.MULTILINE,
)
MARKDOWN_LINK = re.compile(r"\[[^\]]+\]\(([^)]+)\)")


def _dependency_calls(dependant: Any) -> Iterator[Any]:
    yield dependant.call
    for child in dependant.dependencies:
        yield from _dependency_calls(child)


def auth_kind(route: APIRoute) -> str:
    """返回路由实际挂载的认证依赖类型；路由级 dependencies 也会递归检查。"""
    calls = set(_dependency_calls(route.dependant))
    from app.api.deps import require_api_key, require_user

    if require_user in calls:
        return "user"
    if require_api_key in calls:
        return "api_key"
    return "public"


def iter_route_modules() -> Iterator[Any]:
    """逐个导入路由模块，避免依赖当前 FastAPI 版本的 IncludedRouter 展开细节。"""
    package_dir = BACKEND / "app" / "api" / "routes"
    for path in sorted(package_dir.glob("*.py")):
        if path.name == "__init__.py":
            continue
        yield importlib.import_module(f"app.api.routes.{path.stem}")


def operation_rows(routes: Iterable[APIRoute]) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for route in routes:
        for method in sorted(route.methods or []):
            method = method.upper()
            if method not in METHODS:
                continue
            rows.append(
                {
                    "method": method,
                    "path": route.path,
                    "auth": auth_kind(route),
                    "endpoint": route.name,
                }
            )
    return sorted(rows, key=lambda row: (row["path"], row["method"]))


def _normalize_doc_path(path: str) -> str:
    """忽略文档查询串和路径参数命名差异，只比较实际路由结构。"""
    path = path.split("?", 1)[0]
    return re.sub(r"\{[^}/]+\}", "{}", path)


def _document_errors(openapi_operations: set[tuple[str, str]]) -> list[str]:
    errors: list[str] = []
    normalized_operations = {
        (method, _normalize_doc_path(path)) for method, path in openapi_operations
    }
    if DOC_PATH.is_file():
        text = DOC_PATH.read_text(encoding="utf-8")
        for method, raw_path in DOC_TABLE_ROW.findall(text):
            path = _normalize_doc_path(raw_path)
            if (method, path) not in normalized_operations:
                errors.append(f"文档 API 路径不在 OpenAPI: {method} {raw_path}")
    else:
        errors.append(f"缺少 API 文档: {DOC_PATH}")

    docs_root = ROOT / "docs"
    for markdown in docs_root.rglob("*.md"):
        text = markdown.read_text(encoding="utf-8")
        for target in MARKDOWN_LINK.findall(text):
            if "://" in target or target.startswith(("#", "mailto:")):
                continue
            relative = target.split("#", 1)[0]
            if not relative:
                continue
            if not (markdown.parent / relative).resolve().exists():
                errors.append(f"失效文档链接: {markdown.relative_to(ROOT)} -> {target}")
    return errors


def authentication_errors(rows: Iterable[dict[str, str]]) -> list[str]:
    """独立函数便于用合成的新匿名路由验证扫描会失败。"""
    errors: list[str] = []
    for row in rows:
        method, path, kind = row["method"], row["path"], row["auth"]
        operation = f"{method} {path}"
        if path in PUBLIC_PATHS:
            if kind != "public":
                errors.append(f"公开白名单端点不应挂载认证: {operation} ({kind})")
            continue
        if path.startswith("/api/"):
            if kind != "user":
                errors.append(f"管理端点必须使用 require_user: {operation} ({kind})")
        elif path.startswith("/v1/"):
            if kind != "api_key":
                errors.append(f"/v1 端点必须使用 require_api_key: {operation} ({kind})")
        else:
            errors.append(f"未纳入公开白名单的未知路径前缀: {operation}")
    return errors


def check_contracts() -> tuple[list[str], dict[str, Any]]:
    from app.main import app

    routes: list[APIRoute] = []
    for module in iter_route_modules():
        routes.extend(route for route in module.router.routes if isinstance(route, APIRoute))
    rows = operation_rows(routes)
    errors: list[str] = authentication_errors(rows)

    schema = app.openapi()
    openapi_operations: set[tuple[str, str]] = set()
    for path, item in schema.get("paths", {}).items():
        for method, operation in item.items():
            upper = method.upper()
            if upper not in METHODS:
                continue
            openapi_operations.add((upper, path))
            if operation.get("security") and not all(
                "HTTPBearer" in requirement for requirement in operation["security"]
            ):
                errors.append(f"OpenAPI 安全方案不是 HTTPBearer: {upper} {path}")

    scanned_operations = {(row["method"], row["path"]) for row in rows}
    for method, path in sorted(openapi_operations - scanned_operations):
        errors.append(f"OpenAPI 操作未被路由鉴权扫描覆盖: {method} {path}")

    for row in rows:
        key = (row["method"], row["path"])
        if key not in openapi_operations:
            errors.append(f"路由未进入应用 OpenAPI（可能未 include）: {key[0]} {key[1]}")
            continue
        operation = schema["paths"][row["path"]][row["method"].lower()]
        if row["auth"] == "public":
            if operation.get("security"):
                errors.append(f"公开端点 OpenAPI 不应声明安全要求: {row['method']} {row['path']}")
        elif not operation.get("security"):
            errors.append(f"受保护端点缺少 OpenAPI security: {row['method']} {row['path']}")

    errors.extend(_document_errors(openapi_operations))
    summary = {
        "root": str(ROOT),
        "operations": len(rows),
        "paths": len({row["path"] for row in rows}),
        "auth_counts": {
            kind: sum(1 for row in rows if row["auth"] == kind)
            for kind in ("public", "user", "api_key")
        },
        "openapi_operations": len(openapi_operations),
        "errors": errors,
        "inventory": rows,
    }
    return errors, summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--format", choices=("text", "json"), default="text")
    parser.add_argument("--write-inventory", type=Path, help="把可重新生成的清单写入 JSON")
    args = parser.parse_args()
    try:
        errors, summary = check_contracts()
    except Exception as exc:  # 导入失败应明确暴露给 CI，而不是静默跳过
        print(f"契约检查无法启动: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2

    if args.write_inventory:
        args.write_inventory.write_text(
            json.dumps(summary["inventory"], ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    if args.format == "json":
        print(json.dumps({k: v for k, v in summary.items() if k != "inventory"}, ensure_ascii=False, indent=2))
    else:
        print(
            f"API contracts: {summary['operations']} operations / "
            f"{summary['paths']} paths; auth={summary['auth_counts']}"
        )
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
    if errors:
        print(f"API contract check failed: {len(errors)} error(s)", file=sys.stderr)
        return 1
    print("API contract check passed" if args.format == "text" else "")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
