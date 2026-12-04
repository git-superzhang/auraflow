"""模型网关共享类型（docs/03-模块/Agent编排.md §3.1、docs/03-模块/模型网关.md §4.1）。

M2 阶段 Agent SDK 尚未落地，`Message` / `TokenDelta` / `ModelOutput` / `ModelProfile`
先集中定义于此；M5 的 Agent SDK 直接复用，避免跨层重复定义与循环依赖。
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class ToolCallFunction(BaseModel):
    name: str
    arguments: str = "{}"


class ToolCall(BaseModel):
    id: str
    type: str = "function"
    function: ToolCallFunction


class Message(BaseModel):
    """对话消息；content 可为空以容纳 assistant tool_calls 或 tool 结果。"""

    role: str = "user"
    content: str | list[dict[str, Any]] | None = None
    tool_calls: list[ToolCall] | None = None
    tool_call_id: str | None = None
    name: str | None = None


class TokenDelta(BaseModel):
    """流式增量。

    末条 `done=True` 的增量携带 `prompt_tokens` / `completion_tokens`
    （对应 Ollama 的 `prompt_eval_count` / `eval_count`），供 TokenStats 统计。
    `thinking` 为思考型模型返回的推理过程增量，可为空。
    """

    delta: str
    thinking: str = ""
    done: bool = False
    prompt_tokens: int = 0
    completion_tokens: int = 0
    usage_received: bool = False
    model: str | None = None
    finish_reason: str | None = None


class ModelOutput(BaseModel):
    """非流式模型输出。"""

    text: str
    thinking: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    # 上游未返回 usage 时为 True；此时 0 是保守占位，不是精确计量。
    usage_estimated: bool = False
    model: str
    tool_calls: list[ToolCall] = Field(default_factory=list)


class ModelProfile(BaseModel):
    """模型 profile（docs/03-模块/模型网关.md §4.1）。

    Ollama 实时字段（params_b / quant / context / role / dim）可在运行时通过
    load_model_profiles() 从 Ollama /api/tags 填入，properties 中可以省略。
    如果 Ollama 不可达或模型未安装，这些字段回退为下方默认值。
    """

    key: str  # .properties 中的 profile 键，如 minicpm-think / qwen3-4b
    name: str  # Ollama 模型名，如 qwen3:4b
    # role / params_b / quant / context / dim 均可从 Ollama tags 实时拉取，
    # properties 中可省略；此处默认值保证 SlotArbiter / ModelGateway 正常工作。
    role: str = "chat"  # fast / general / reasoning / embedding / chat
    params_b: float = 0.0
    quant: str = "unknown"
    context: int = 4096
    dim: int | None = None
    keep_alive: str
    slot: int  # 1=快模型, 2=Embedding竞争, 3=通用/推理竞争
    allow_cloud: bool
    tags: list[str] = Field(default_factory=list)
    temperature: float = 0.3
    num_predict: int = 1024

    @property
    def keep_alive_value(self) -> str | int:
        """把 "-1" 这类整数字符串转成 int，其余（如 "30m"）原样返回。"""
        try:
            return int(self.keep_alive)
        except ValueError:
            return self.keep_alive

    def chat_options(self) -> dict[str, int | float]:
        """转换为 Ollama /api/chat 的 options。"""
        return {
            "num_ctx": self.context,
            "num_predict": self.num_predict,
            "temperature": self.temperature,
        }
