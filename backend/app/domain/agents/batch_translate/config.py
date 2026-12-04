"""batch_translate 配置 Schema（P8）。字段与 BatchTranslateInput 对齐。"""

from __future__ import annotations

CONFIG_SCHEMA: dict = {
    "type": "object",
    "title": "批量翻译参数",
    "properties": {
        "model": {
            "type": "string",
            "title": "模型",
            "description": "可选：角色锚点 fast/general/reasoning/cloud 或 registry key；留空使用 general，主模型不可用时自动按锚点候选降级",
        },
        "source_lang": {
            "type": "string",
            "default": "zh",
            "title": "源语言",
            "description": "zh / en / ja 等；留空自动检测",
        },
        "target_lang": {
            "type": "string",
            "default": "en",
            "title": "目标语言",
        },
    },
    "additionalProperties": False,
}

CONFIG_DEFAULTS: dict = {}

# P8：Agent 分类（chat / batch / system / adapter）
CATEGORY = "batch"
