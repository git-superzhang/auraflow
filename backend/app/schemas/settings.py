"""运行时配置契约（模型锚点 + 联网搜索参数）。

P6 起模型锚点由「字符串」改为 `{primary, fallback[]}` 结构：
- primary / fallback 均为 registry key（不再是 Ollama 精确名）；
- fallback 为有序候选，primary 失败后依次尝试；
- 读取端兼容旧格式（纯字符串自动转换为单候选）。
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class AnchorBinding(BaseModel):
    """角色锚点：主模型 + 有序降级候选。

    primary 允许空字符串（min_length=0）表示「未配置」——
    decision / reasoning / embedding 三个核心锚点未配置时，三层路由对应阶段自动跳过。
    """

    primary: str = Field(default="", description="主模型 registry key（空字符串表示未配置）")
    fallback: list[str] = Field(default_factory=list, description="有序降级候选 registry key")

    @field_validator("fallback", mode="before")
    @classmethod
    def _normalize_fallback(cls, value: Any) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            return [value] if value else []
        return [str(item) for item in value if str(item)]


def _coerce_binding(value: Any) -> Any:
    """兼容旧格式：`"minicpm-think"` → `{"primary": "minicpm-think"}`。"""
    if isinstance(value, str):
        return {"primary": value}
    return value


class ModelSettings(BaseModel):
    """运行时模型锚点与推理参数。

    角色语义：
      - chat：对话窗口统一模型（通用对话窗口唯一模型）
      - fast：快模型（分类/摘要/直答）
      - general：通用模型（联网合成/报告）
      - reasoning：思考模型（推理/数学/代码；也作为路由兜底复核）
      - embedding：检索 / 入库向量化（维度需与索引一致）
      - decision：三层路由「决策式意图识别」层（优先级：向量层命中 → 决策模型 → reasoning 兜底）

    核心锚点（reasoning / embedding / decision）均无硬编码默认值 —— 用户未配置则空字符串，
    三层路由对应阶段自动跳过。DB 旧存量里可能带废弃的 router 字段，pydantic extra="ignore" 自动忽略。
    """

    model_config = ConfigDict(extra="ignore")

    chat: AnchorBinding | None = Field(default=None, description="对话模型（通用对话窗口唯一模型）")
    fast: AnchorBinding | None = Field(default=None, description="快模型（分类/摘要/直答）")
    general: AnchorBinding | None = Field(default=None, description="通用模型（联网合成/报告）")
    reasoning: AnchorBinding | None = Field(default=None, description="思考模型（推理/数学/代码；也作为路由兜底复核）")
    embedding: AnchorBinding | None = Field(default=None, description="向量模型（检索/入库向量化，维度需与索引一致）")
    decision: AnchorBinding | None = Field(default=None, description="三层路由「决策式意图识别」层")
    cloud: AnchorBinding | None = Field(default=None, description="云端模型（openai_compat 等远程 Provider 的统一入口）")
    temperature: float = Field(default=0.3, ge=0.0, le=2.0)
    top_p: float = Field(default=0.9, ge=0.0, le=1.0)
    top_k: int = Field(default=40, ge=0, le=200)
    num_ctx: int = Field(default=8192, ge=512, le=131072)

    @field_validator(
        "chat", "fast", "general", "reasoning", "embedding", "decision", "cloud", mode="before"
    )
    @classmethod
    def _coerce_legacy(cls, value: Any) -> Any:
        return _coerce_binding(value)

    @model_validator(mode="after")
    def _fill_legacy(self) -> "ModelSettings":
        """从已有字段推导缺失角色 — 任意演进版本的 DB 存量都能过校验。

        规则：
        - chat / fast / general 需要至少一个回退（对话窗口必须有可用模型）
        - reasoning / embedding / decision / cloud 无硬编码默认值 — 用户没配就是空字符串
        """
        # chat ← general ← fast 的回退链
        if self.general is None and self.fast is not None:
            self.general = AnchorBinding(primary=self.fast.primary)
        if self.chat is None and self.general is not None:
            self.chat = AnchorBinding(primary=self.general.primary)
        if self.fast is None and self.general is not None:
            self.fast = AnchorBinding(primary=self.general.primary)
        # reasoning / embedding / decision / cloud 无硬编码默认 — 用户未配置则 primary=""
        if self.reasoning is None:
            self.reasoning = AnchorBinding(primary="")
        if self.embedding is None:
            self.embedding = AnchorBinding(primary="")
        if self.decision is None:
            self.decision = AnchorBinding(primary="")
        if self.cloud is None:
            self.cloud = AnchorBinding(primary="")
        return self

    def binding(self, role: str) -> AnchorBinding:
        """按角色名取锚点；未知角色回退 chat。"""
        value = getattr(self, role, None)
        if value is not None and role in {
            "chat", "fast", "general", "reasoning", "embedding", "decision", "cloud",
        }:
            return value
        return self.chat  # type: ignore[return-value]

    def primary(self, role: str) -> str:
        return self.binding(role).primary


class SearchSettings(BaseModel):
    """联网搜索管线参数（抓取 / 清洗 / 分块 / 召回）。"""

    max_results: int = Field(default=3, ge=1, le=20, description="单轮搜索返回结果上限")
    fetch_max_pages: int = Field(default=5, ge=1, le=20, description="每轮最多抓取网页数")
    fetch_concurrency: int = Field(default=3, ge=1, le=10, description="并发抓取数")
    fetch_timeout_s: float = Field(default=10.0, ge=1.0, le=60.0, description="单页抓取超时（秒）")
    clean_max_chars_per_page: int = Field(default=2500, ge=200, le=20000, description="单页清洗后最大字数")
    clean_min_chars_per_page: int = Field(default=1500, ge=0, le=20000, description="单页清洗后最小字数")
    clean_total_context_max: int = Field(default=4000, ge=500, le=100000, description="清洗后总上下文上限")
    chunk_size: int = Field(default=450, ge=100, le=2000, description="分块大小")
    chunk_overlap: int = Field(default=75, ge=0, le=1000, description="分块重叠")
    retrieval_top_k: int = Field(default=2, ge=1, le=10, description="召回 Top-K")
    retrieval_min_score: float = Field(default=0.35, ge=0.0, le=1.0, description="召回最低相关度（BM25 归一化分）")
    max_rounds: int = Field(default=1, ge=1, le=5, description="最多搜索轮次")


class RouterSettings(BaseModel):
    """三层路由兜底策略：决策模型低置信时用 reasoning 模型重新分类。"""

    fallback_enabled: bool = Field(default=True, description="是否启用低置信生成式重路由")
    fallback_threshold: float = Field(
        default=0.5, ge=0.0, le=1.0, description="决策模型置信度低于该值时触发重路由"
    )
    fallback_timeout_s: float = Field(
        default=120.0, ge=1.0, le=600.0, description="兜底模型调用超时（秒）"
    )


class RuntimeSettingsPayload(BaseModel):
    """运行时配置完整快照。"""

    model: ModelSettings
    search: SearchSettings
    router: RouterSettings = Field(default_factory=RouterSettings)


class SettingsResponse(BaseModel):
    """GET / PUT / reset 的统一响应：当前值 + 默认值。"""

    current: RuntimeSettingsPayload
    defaults: RuntimeSettingsPayload
