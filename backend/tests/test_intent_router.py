"""纯意图路由客户端（Ollama /v1/systemone + chat fallback）测试。"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from app.infra import intent_router

SAFE_DEFAULT = {"intent": "chat", "confidence": 0.0, "probabilities": {}, "fallback": True}

_OK_SYSTEMONE_BODY = {
    "model": "d1router",
    "answers": {
        "intent": {
            "type": "choice",
            "choice": "chat",
            "probabilities": {"chat": 0.415, "search": 0.213},
            "confidence": 0.415,
        }
    },
}

# chat fallback 返回 content 是 JSON 字符串
_OK_CHAT_CONTENT = (
    '{"intent":"search","confidence":0.82,"probabilities":{"search":0.82,"chat":0.05}}'
)


class FakeResponse:
    def __init__(self, status_code: int = 200, data: Any = None, text: str = "") -> None:
        self.status_code = status_code
        self._data = data
        self.text = text

    def json(self) -> Any:
        return self._data


class FakeClient:
    """模拟 httpx.Client：按请求路径返回预设响应或抛异常。"""

    def __init__(
        self,
        responses: dict[str, FakeResponse] | None = None,
        error: Exception | None = None,
    ):
        # responses 是 dict[path, FakeResponse]，例如 {"/v1/systemone": FakeResponse(...)}
        self._responses = responses or {}
        self._error = error
        self.last: list[dict[str, Any]] = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def post(self, path: str, *, json: Any = None, timeout: Any = None, **kw) -> FakeResponse:
        call: dict[str, Any] = {"path": path, "json": json, "timeout": timeout}
        self.last.append(call)
        if self._error is not None:
            raise self._error
        resp = self._responses.get(path)
        if resp is None:
            # 默认 200 + 空响应（让解析失败 → SAFE_DEFAULT）
            return FakeResponse(status_code=200, data={})
        return resp


def _install(monkeypatch: pytest.MonkeyPatch, client: FakeClient) -> None:
    """替换 httpx.Client 让 route() 内部 with 语句拿到我们的 fake。"""
    monkeypatch.setattr(httpx, "Client", lambda *a, **kw: client)


def test_route_systemone_success_and_request_shape(monkeypatch: pytest.MonkeyPatch) -> None:
    client = FakeClient(responses={"/v1/systemone": FakeResponse(data=_OK_SYSTEMONE_BODY)})
    _install(monkeypatch, client)

    result = intent_router.route("解释一下 keep_alive", model="d1router", base_url="http://ollama:11434")

    assert result == {
        "intent": "chat",
        "confidence": 0.415,
        "probabilities": {"chat": 0.415, "search": 0.213},
        "fallback": False,
    }
    assert client.last and client.last[0]["path"] == "/v1/systemone"
    # timeout 由 IntentRouter.route() 默认 120 → 传给 httpx.Client 构造时使用；post 调用不显式带 timeout kwarg

    payload = client.last[0]["json"]
    assert payload["model"] == "d1router"
    assert payload["state"] == "解释一下 keep_alive"
    assert payload["keep_alive"] == "30m"
    assert set(payload) == {"model", "state", "questions", "keep_alive"}

    questions = payload["questions"]
    assert set(questions) == {"intent"}
    assert questions["intent"]["type"] == "choice"
    assert list(questions["intent"]["criteria"]) == [
        "chat", "translate", "rewrite", "summarize",
        "math", "logic", "code", "search",
    ]


def test_route_systemone_404_degrades_to_chat(monkeypatch: pytest.MonkeyPatch) -> None:
    """Provider 没有 systemone 端点时（404），自动降级到 chat fallback。"""
    client = FakeClient(
        responses={
            "/v1/systemone": FakeResponse(status_code=404, data={}),
            "/v1/chat/completions": FakeResponse(
                data={"choices": [{"message": {"content": _OK_CHAT_CONTENT}}]}
            ),
        }
    )
    _install(monkeypatch, client)

    result = intent_router.route("最新AI新闻", model="qwen-flash", base_url="https://maas.qianwenaiapi.com/compatible-mode")

    assert result["intent"] == "search"
    assert result["confidence"] == 0.82
    assert result["fallback"] is False
    assert len(client.last) == 2
    assert client.last[0]["path"] == "/v1/systemone"
    assert client.last[1]["path"] == "/v1/chat/completions"


@pytest.mark.parametrize("status", [413, 500])
def test_route_http_error_returns_safe_default(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    client = FakeClient(
        responses={"/v1/systemone": FakeResponse(status_code=status, data={})}
    )
    _install(monkeypatch, client)
    assert intent_router.route("x", model="m", base_url="http://h") == SAFE_DEFAULT


def test_route_timeout_returns_safe_default(monkeypatch: pytest.MonkeyPatch) -> None:
    client = FakeClient(error=httpx.ReadTimeout("timeout"))
    _install(monkeypatch, client)
    assert intent_router.route("x", model="m", base_url="http://h") == SAFE_DEFAULT


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"answers": {}},
        {"answers": {"intent": {"choice": "chat"}}},
        {"answers": {"intent": {"choice": "unknown", "confidence": 0.5, "probabilities": {}}}},
        {
            "answers": {
                "intent": {
                    "choice": "chat",
                    "confidence": 1.5,
                    "probabilities": {},
                }
            }
        },
    ],
)
def test_route_invalid_systemone_body_falls_back_to_chat(
    monkeypatch: pytest.MonkeyPatch, body: dict[str, Any]
) -> None:
    """systemone 返回格式不合法 → 降级 chat fallback。chat 也返回空 → SAFE_DEFAULT。"""
    client = FakeClient(
        responses={
            "/v1/systemone": FakeResponse(data=body),
            "/v1/chat/completions": FakeResponse(status_code=200, data={"choices": [{"message": {"content": "not-json"}}]}),
        }
    )
    _install(monkeypatch, client)
    result = intent_router.route("x", model="m", base_url="http://h")
    # chat 也解析不了 → SAFE_DEFAULT
    assert result == SAFE_DEFAULT
    assert len(client.last) >= 2
