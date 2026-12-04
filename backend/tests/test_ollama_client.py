"""M2 验收测试：Ollama HTTP 适配器（使用 httpx MockTransport，不依赖外部服务）。"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest

from app.infra.model_types import Message
from app.infra.ollama_client import ClientError, NetworkError, OllamaClient


def run_with_transport(handler: Any, scenario: Any) -> Any:
    """用 MockTransport 构造客户端并执行异步场景。"""

    async def runner() -> Any:
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport, base_url="http://ollama.test") as http:
            client = OllamaClient("http://ollama.test", client=http)
            return await scenario(client)

    return asyncio.run(runner())


def test_chat_non_stream_json_payload() -> None:
    """非流式 chat：format=json、keep_alive、options 正确下发并解析 token。"""
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["path"] = request.url.path
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "model": "qwen3:4b",
                "message": {"role": "assistant", "content": '{"a": 1}'},
                "done": True,
                "prompt_eval_count": 12,
                "eval_count": 48,
            },
        )

    async def scenario(client: OllamaClient) -> Any:
        return await client.chat(
            "qwen3:4b",
            [Message(role="user", content="hi")],
            options={"num_ctx": 8192, "temperature": 0.0},
            keep_alive=30,
            json_format=True,
        )

    output = run_with_transport(handler, scenario)
    assert captured["path"] == "/api/chat"
    assert captured["body"]["stream"] is False
    assert captured["body"]["format"] == "json"
    assert captured["body"]["keep_alive"] == 30
    assert captured["body"]["options"] == {"num_ctx": 8192, "temperature": 0.0}
    assert output.text == '{"a": 1}'
    assert output.prompt_tokens == 12
    assert output.completion_tokens == 48


def test_chat_stream_parses_deltas_and_done_counts() -> None:
    """流式 chat：逐条增量，末条 done=True 携带 token 统计。"""
    content = (
        '{"message":{"role":"assistant","content":"你"},"done":false}\n'
        '{"message":{"role":"assistant","content":"好"},"done":true,'
        '"prompt_eval_count":3,"eval_count":2}\n'
    )

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=content.encode("utf-8"))

    async def scenario(client: OllamaClient) -> list[Any]:
        return [
            delta
            async for delta in client.chat_stream(
                "minicpm5-2b-think", [{"role": "user", "content": "hi"}]
            )
        ]

    deltas = run_with_transport(handler, scenario)
    assert "".join(delta.delta for delta in deltas) == "你好"
    assert deltas[-1].done is True
    assert deltas[-1].prompt_tokens == 3
    assert deltas[-1].completion_tokens == 2


def test_embed_and_tags() -> None:
    """embed 解析向量与 token；tags 返回模型列表。"""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/embed":
            return httpx.Response(
                200, json={"embeddings": [[0.1, 0.2]], "prompt_eval_count": 5}
            )
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "bge-m3"}]})
        return httpx.Response(404)

    async def scenario(client: OllamaClient) -> tuple[Any, list[dict[str, Any]]]:
        result = await client.embed("bge-m3", ["hello"])
        models = await client.tags()
        return result, models

    result, models = run_with_transport(handler, scenario)
    assert result.embeddings == [[0.1, 0.2]]
    assert result.prompt_tokens == 5
    assert models == [{"name": "bge-m3"}]


def test_retry_on_5xx_then_success(monkeypatch: pytest.MonkeyPatch) -> None:
    """5xx 重试后成功（退避置 0，避免测试等待）。"""
    monkeypatch.setattr("app.infra.ollama_client.RETRY_BACKOFF_BASE", 0.0)
    calls = {"count": 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        if calls["count"] == 1:
            return httpx.Response(500, json={"error": "boom"})
        return httpx.Response(
            200,
            json={
                "model": "minicpm5-2b-think",
                "message": {"content": "ok"},
                "done": True,
                "prompt_eval_count": 1,
                "eval_count": 1,
            },
        )

    async def scenario(client: OllamaClient) -> Any:
        return await client.chat("minicpm5-2b-think", [{"role": "user", "content": "hi"}])

    output = run_with_transport(handler, scenario)
    assert calls["count"] == 2
    assert output.text == "ok"


def test_4xx_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    """4xx 不重试，直接抛 ClientError。"""
    monkeypatch.setattr("app.infra.ollama_client.RETRY_BACKOFF_BASE", 0.0)
    calls = {"count": 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        return httpx.Response(404, json={"error": "model not found"})

    async def scenario(client: OllamaClient) -> Any:
        return await client.chat("missing", [{"role": "user", "content": "hi"}])

    with pytest.raises(ClientError):
        run_with_transport(handler, scenario)
    assert calls["count"] == 1


def test_network_error_mapped(monkeypatch: pytest.MonkeyPatch) -> None:
    """连接失败映射为 NetworkError。"""
    monkeypatch.setattr("app.infra.ollama_client.RETRY_BACKOFF_BASE", 0.0)

    def handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    async def scenario(client: OllamaClient) -> Any:
        return await client.chat("minicpm5-2b-think", [{"role": "user", "content": "hi"}])

    with pytest.raises(NetworkError):
        run_with_transport(handler, scenario)


def test_unload_uses_keep_alive_zero() -> None:
    """unload 通过 keep_alive=0 触发释放；Embedding 走 /api/embed。"""
    captured: list[tuple[str, dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={"done": True, "embeddings": []})

    async def scenario(client: OllamaClient) -> None:
        await client.unload("qwen3:4b")
        await client.unload("bge-m3", embedding=True)

    run_with_transport(handler, scenario)
    assert captured[0] == (
        "/api/generate",
        {"model": "qwen3:4b", "prompt": "", "stream": False, "keep_alive": 0},
    )
    assert captured[1] == ("/api/embed", {"model": "bge-m3", "input": [""], "keep_alive": 0})
