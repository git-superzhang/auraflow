"""web_archive 配置 Schema（P8）。字段与 WebArchiveInput 对齐。"""

from __future__ import annotations

CONFIG_SCHEMA: dict = {
    "type": "object",
    "title": "网页归档参数",
    "properties": {
        "depth": {
            "type": "integer",
            "default": 1,
            "minimum": 1,
            "maximum": 5,
            "title": "镜像深度",
            "description": "等价 wget --mirror 的递归深度",
        },
        "convert_links": {
            "type": "boolean",
            "default": True,
            "title": "转换链接",
            "description": "是否把页面内链接转换为本地相对路径",
        },
    },
    "additionalProperties": False,
}

CONFIG_DEFAULTS: dict = {}

# P8：Agent 分类（chat / batch / system / adapter）
CATEGORY = "batch"
