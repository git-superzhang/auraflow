"""联网判定领域模型（docs/03-模块/搜索管线.md §3.3）。"""

from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


class IntentLabel(str, Enum):
    """意图标签。"""

    CHAT = "chat"
    TRANSLATE = "translate"
    REWRITE = "rewrite"
    SUMMARIZE = "summarize"
    MATH = "math"
    LOGIC = "logic"
    CODE = "code"
    SEARCH = "search"


class RouterDecision(BaseModel):
    """意图路由结果映射出的统一判定，供调用方决定后续链路。"""

    need_search: bool
    label: IntentLabel
    confidence: float = Field(ge=0.0, le=1.0)
    reason: str
    rewritten_queries: list[str] = Field(default_factory=list, max_length=3)
    fallback_label: IntentLabel | None = None

    @property
    def source(self) -> str:
        """判定来源：forced=强制，mode=手动/空输入，rule=硬规则，fallback=降级，model=模型。"""
        reason = self.reason
        if reason == "force_search":
            return "forced"
        if reason in {"search_mode_none", "empty_query"}:
            return "mode"
        if reason.startswith("hard_rule_"):
            return "rule"
        if reason == "router_fallback" or reason.startswith("low_confidence_fallback"):
            return "fallback"
        return "model"


class RouteRequest(BaseModel):
    """对外路由接口的请求体。"""

    state: str = Field(min_length=1, description="用户原始输入，不拼接对话历史")
    task: str | None = Field(
        default=None, description="task 命名空间；缺省使用 general_chat，测试可用 router_test"
    )


class RouteResult(BaseModel):
    """对外路由结果；intent 允许 task 自定义标签。"""

    intent: IntentLabel | str
    confidence: float = Field(ge=0.0, le=1.0)
    probabilities: dict[str, float] = Field(default_factory=dict)
    fallback: bool = Field(description="三层路由决策模型是否失败并返回安全默认值")
    source: Literal["decision", "generative", "vector", "blacklist"] = Field(
        description="最终结果的产出方"
    )
    model: str = Field(description="实际产出最终 intent 的模型")
    low_confidence: bool = Field(default=False, description="是否因低置信触发了生成式重路由")
    vector_hit: bool = Field(default=False, description="是否由向量层命中返回")
    vector_id: str | None = Field(default=None, description="命中的向量样本 id")
    elapsed_ms: int = 0
    trace: list[dict[str, Any]] = Field(
        default_factory=list, description="执行全流程：各阶段的请求、原始返回与解析"
    )

    @field_validator("intent", mode="before")
    @classmethod
    def _preserve_builtin_enum(cls, value: Any) -> Any:
        # 内置标签保持 IntentLabel（调用方可用 .value）；未知自定义标签保留字符串。
        if isinstance(value, str):
            try:
                return IntentLabel(value)
            except ValueError:
                return value
        return value
