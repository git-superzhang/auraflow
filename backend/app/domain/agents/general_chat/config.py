"""general_chat 配置 Schema（P8）。字段与 ChatInput 对齐。

config_schema 描述 params 对象，驱动前端通用表单渲染；
config_defaults 为 Agent 提供开箱即用的默认值。
"""

from __future__ import annotations

CONFIG_SCHEMA: dict = {
    "type": "object",
    "title": "通用对话参数",
    "properties": {
        "model": {
            "type": "string",
            "title": "模型",
            "description": "可选：角色锚点 chat/fast/general/reasoning/cloud 或 registry key；留空使用 chat，主模型不可用时自动按锚点候选降级",
        },
        "search_mode": {
            "type": "string",
            "enum": ["auto", "none", "force_search"],
            "default": "auto",
            "title": "联网模式",
            "description": "auto=路由判定 / none=仅本地 / force_search=强制联网",
        },
    },
    "additionalProperties": False,
}

CONFIG_DEFAULTS: dict = {}
