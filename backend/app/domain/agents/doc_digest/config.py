"""doc_digest 配置 Schema（P8）。字段与 DocDigestInput 对齐。"""

from __future__ import annotations

CONFIG_SCHEMA: dict = {
    "type": "object",
    "title": "文档摘要参数",
    "properties": {
        "model": {
            "type": "string",
            "title": "模型",
            "description": "可选：角色锚点 fast/general/reasoning/cloud 或 registry key；留空使用 general，主模型不可用时自动按锚点候选降级",
        },
        "max_chars": {
            "type": "integer",
            "default": 2000,
            "minimum": 100,
            "maximum": 20000,
            "title": "单段最大字符数",
            "description": "超长文档按该长度切段摘要",
        },
    },
    "additionalProperties": False,
}

CONFIG_DEFAULTS: dict = {}

# P8：Agent 分类（chat / batch / system / adapter）
CATEGORY = "batch"
