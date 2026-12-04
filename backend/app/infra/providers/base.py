"""Provider 抽象：错误族、能力声明、归一化参数与解析结果。

设计要点（P6 §4）：

- 三个适配器（Ollama / llama.cpp / 云端 OpenAI 兼容）实现同一协议；
- 业务代码只接触 `ModelGateway`，不得直接 import httpx 或适配器实现；
- 错误四分类沿用旧 `ollama_client` 语义，重试与降级判断都基于这里。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from app.infra.model_types import Message, ModelOutput, TokenDelta

ProviderType = str  # "ollama" | "llamacpp" | "openai_compat"

ROLE_NAMES = (
    "chat",
    "fast",
    "general",
    "reasoning",
    "embedding",
    "decision",
    "cloud",
    "router",
    "other",
)


class ProviderError(RuntimeError):
    """Provider 调用异常基类。"""


class NetworkError(ProviderError):
    """网络层错误（连接失败、超时、传输中断）。"""


class ModelTimeoutError(NetworkError):
    """模型请求超时（通常是流式生成期间长时间无数据或读超时）。"""


class ServerError(ProviderError):
    """服务端错误（5xx / 429），可重试，也可作为 fallback 触发条件。"""


class ClientError(ProviderError):
    """请求错误（4xx），不重试。"""


class ModelNotRegistered(ProviderError):
    """引用了注册表中不存在的模型（P6 反转：未注册模型不参与调度）。"""

    def __init__(self, key: str) -> None:
        super().__init__(f"模型未注册: {key}")
        self.key = key


class ModelNotConfigured(ProviderError):
    """角色锚点未绑定任何可用模型（或绑定模型均未注册）。

    与 ModelNotRegistered 区分：这里代表「配置缺失」，业务层可直接提示用户去配置，
    而不是当成一次普通的 404 模型错误。
    """

    def __init__(self, role: str, detail: str = "") -> None:
        message = (
            f"未配置模型：角色锚点「{role}」没有可用模型，"
            "请到「设置 → 模型锚点」绑定主模型与降级候选，"
            "或在本 Agent 配置 / 编排步骤参数中填写 `model`（角色名如 fast/general，或 registry key）"
        )
        if detail:
            message = f"{message}。{detail}"
        super().__init__(message)
        self.role = role


@dataclass(slots=True)
class ProviderCapabilities:
    """Provider 能力声明，决定网关侧行为（生命周期、探活、JSON 下推等）。"""

    chat: bool = True
    stream: bool = True
    embeddings: bool = False
    lifecycle: bool = False  # 是否支持运行时 load/unload（仅 Ollama）
    json_schema: bool = False
    list_models: bool = True


@dataclass(slots=True)
class ProviderModelRef:
    """Provider 上的候选模型（仅用于注册表单预填，不自动入库）。"""

    model_id: str
    display_name: str = ""
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class ChatOptions:
    """归一化推理参数，由各适配器映射到自身协议字段。"""

    temperature: float | None = None
    max_tokens: int | None = None
    num_ctx: int | None = None
    keep_alive: str | int | None = None
    top_p: float | None = None
    top_k: int | None = None
    stop: list[str] | None = None
    response_format: dict[str, Any] | None = None
    tools: list[dict[str, Any]] | None = None
    tool_choice: Any | None = None
    extra_body: dict[str, Any] | None = None
    """Provider-specific 额外请求参数（如千问 enable_thinking=True、Anthropic budget_tokens 等）。

    仅 openai_compat / 云端 Provider 会透传到请求体；Ollama / llama.cpp 等本地 Provider 忽略。
    """


@dataclass(slots=True)
class ResolvedModel:
    """注册模型 + Provider 的运行时视图（由 RegistryResolver 产出）。"""

    key: str
    model_id: str
    display_name: str
    role: str
    provider_key: str
    provider_type: ProviderType
    base_url: str
    timeout_s: float = 60.0
    context: int | None = None
    dim: int | None = None
    params_b: float | None = None
    quant: str | None = None
    capabilities: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    temperature: float | None = None
    max_tokens: int | None = None
    keep_alive: str | int | None = None
    slot_type: str = "resident"   # resident 常驻 / exclusive 互斥槽
    provider_extra_json: str | None = None
    input_cost_per_million: float = 0.0
    output_cost_per_million: float = 0.0
    """Provider-specific 额外请求参数（JSON 字符串）。
    
    解析后会 merge 到 ChatOptions.extra_body，最终透传给 openai_compat Provider 的请求体。
    示例：qwen4-max 的 {"enable_thinking": true}。
    """

    @property
    def is_embedding(self) -> bool:
        return self.role == "embedding"

    @property
    def provider_extra(self) -> dict[str, Any] | None:
        """解析 provider_extra_json → dict（失败返回 None）。"""
        import json
        if not self.provider_extra_json:
            return None
        try:
            data = json.loads(self.provider_extra_json)
        except Exception:
            return None
        return data if isinstance(data, dict) else None


@runtime_checkable
class ProviderAdapter(Protocol):
    """所有 Provider 适配器的统一协议。"""

    type: ProviderType
    caps: ProviderCapabilities

    async def ping(self, *, timeout_s: float = 5.0) -> bool: ...

    async def list_models(self, *, timeout_s: float = 10.0) -> list[ProviderModelRef]: ...

    async def list_loaded_models(self, *, timeout_s: float = 10.0) -> list[str]:
        """查询 Provider 端当前已加载到内存的 model_id 列表（可选能力）。

        未实现的 Provider 返回空列表；业务代码用 getattr 探测是否支持。
        Ollama 对应 /api/ps、llama.cpp 对应 slot-management 查询。
        """
        return []

    async def chat(
        self,
        model_id: str,
        messages: Sequence[Message | Mapping[str, Any]],
        *,
        options: ChatOptions | None = None,
        json_mode: bool = False,
        timeout_s: float = 60.0,
    ) -> ModelOutput: ...

    def stream(
        self,
        model_id: str,
        messages: Sequence[Message | Mapping[str, Any]],
        *,
        options: ChatOptions | None = None,
        timeout_s: float = 60.0,
    ) -> AsyncIterator[TokenDelta]: ...

    async def embed(
        self,
        model_id: str,
        texts: list[str] | str,
        *,
        timeout_s: float = 60.0,
    ) -> Any: ...

    async def aclose(self) -> None: ...


def message_dicts(
    messages: Sequence[Message | Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """保留 tool_calls/tool_call_id；普通消息仍只含 role/content。"""
    result: list[dict[str, Any]] = []
    for item in messages:
        data = item.model_dump(exclude_none=True) if isinstance(item, Message) else dict(item)
        if "content" not in data:
            data["content"] = ""
        if isinstance(data.get("tool_calls"), list):
            data["tool_calls"] = [
                call.model_dump(exclude_none=True) if hasattr(call, "model_dump") else call
                for call in data["tool_calls"]
            ]
        result.append(data)
    return result
