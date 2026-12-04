"""document 配置 Schema（P8）。字段与 DocumentInput 对齐。"""

from __future__ import annotations

CONFIG_SCHEMA: dict = {
    "type": "object",
    "title": "文档解析参数",
    "properties": {
        "tags": {
            "type": "array",
            "items": {"type": "string"},
            "default": [],
            "title": "默认标签",
            "description": "解析完成后自动附加到文档的标签",
        },
    },
    "additionalProperties": False,
}

CONFIG_DEFAULTS: dict = {}

# P8：Agent 分类（chat / batch / system / adapter）
CATEGORY = "system"
