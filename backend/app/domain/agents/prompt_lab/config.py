"""prompt_lab 配置 Schema（P8）。字段与 PromptLabInput 对齐。"""

from __future__ import annotations

CONFIG_SCHEMA: dict = {
    "type": "object",
    "title": "Prompt 实验参数",
    "properties": {
        "model": {
            "type": "string",
            "title": "模型",
            "description": "可选：角色锚点 fast/general/reasoning/cloud 或 registry key；留空使用 reasoning，主模型不可用时自动按锚点候选降级",
        },
        "iterations_per_variant": {
            "type": "integer",
            "default": 1,
            "minimum": 1,
            "maximum": 10,
            "title": "每个变体重复次数",
        },
    },
    "additionalProperties": False,
}

CONFIG_DEFAULTS: dict = {}

# P8：Agent 分类（chat / batch / system / adapter）
CATEGORY = "batch"
