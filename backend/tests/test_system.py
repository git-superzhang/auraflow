"""M1 验收测试：系统探针、配置加载、日志格式。"""

from __future__ import annotations

import json
import logging

from fastapi.testclient import TestClient

from app.config import get_config
from app.logging_conf import JsonFormatter
from app.main import app


def auth_headers(client: TestClient) -> dict[str, str]:
    token = client.post(
        "/api/auth/login", json={"username": "admin", "password": "admin123"}
    ).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def test_healthz() -> None:
    """/healthz 存活探针返回 200。"""
    with TestClient(app) as client:
        response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_readyz_shape() -> None:
    """/readyz 返回就绪结构；外部服务未就绪时为 503 且给出原因。"""
    with TestClient(app) as client:
        response = client.get("/readyz")
    assert response.status_code in (200, 503)
    body = response.json()
    assert body["status"] in {"ready", "not_ready"}
    assert set(body["dependencies"]) == {"ollama", "ollama_embed", "sqlite", "searxng"}
    assert isinstance(body["mem_available_mb"], int)
    if response.status_code == 503:
        assert body["reasons"]


def test_system_health_shape() -> None:
    """/api/system/health 返回版本、运行时长与依赖状态（契约 04 §2.2：需鉴权）。"""
    with TestClient(app) as client:
        response = client.get("/api/system/health", headers=auth_headers(client))
    assert response.status_code == 200
    body = response.json()
    assert body["status"] in {"ok", "degraded"}
    assert body["version"] == "0.1.0"
    assert isinstance(body["uptime_s"], int)
    assert set(body["dependencies"]) == {"ollama", "ollama_embed", "sqlite", "searxng"}


def test_config_loads_properties() -> None:
    """业务 .properties 被加载并可类型化读取（模型清单位于数据库注册表）。"""
    cfg = get_config()
    assert cfg.get("search.retrieval.top_k") == "2"  # 优化合成阶段时从 3 调为 2
    assert cfg.get_int("task.default_timeout_s") == 600
    assert cfg.get_int("knowledge.chunk.size") == 500
    assert cfg.get("anchor.fast") == "minicpm-think"
    assert cfg.get("anchor.general") == "qwen3-4b"
    assert cfg.get("anchor.embedding.default") == "bge-base-zh"


def test_async_database_url() -> None:
    """同步 URL 自动转换为 aiosqlite 异步 URL。"""
    assert get_config().async_database_url.startswith("sqlite+aiosqlite://")


def test_json_log_format() -> None:
    """结构化日志输出单行 JSON，且包含约定字段。"""
    record = logging.LogRecord("test", logging.INFO, __file__, 1, "hello", None, None)
    record.event = "unit_test"
    payload = json.loads(JsonFormatter().format(record))
    assert payload["level"] == "INFO"
    assert payload["message"] == "hello"
    assert payload["event"] == "unit_test"
    assert payload["request_id"] is None
    assert payload["ts"].endswith("Z")
