"""batch_label 配置 Schema（P8）。字段与 BatchLabelInput 对齐。"""

from __future__ import annotations

CONFIG_SCHEMA: dict = {
    "type": "object",
    "title": "批量标注参数",
    "properties": {
        "model": {
            "type": "string",
            "title": "模型",
            "description": "可选：角色锚点 fast/general/reasoning/cloud 或 registry key；留空使用 fast，主模型不可用时自动按锚点候选降级",
        },
        "labels": {
            "type": "array",
            "items": {"type": "string"},
            "default": ["chat", "translate", "rewrite", "summarize", "search"],
            "title": "标签集合",
            "description": "每行一个标签，或逗号分隔",
        },
    },
    "additionalProperties": False,
}

CONFIG_DEFAULTS: dict = {}

# P8：Agent 分类（chat / batch / system / adapter）
CATEGORY = "batch"
