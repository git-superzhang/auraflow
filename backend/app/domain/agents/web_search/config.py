"""web_search 配置 Schema（P8）。

字段名与 WebSearchInput 保持一致，配置实例的 params 会作为步骤默认入参合并。
"""

from __future__ import annotations

CONFIG_SCHEMA: dict = {
    "type": "object",
    "title": "联网搜索参数",
    "properties": {
        "model": {
            "type": "string",
            "title": "合成模型",
            "description": "可选：角色锚点 fast/general/reasoning/cloud 或 registry key；留空使用 general，主模型不可用时自动按锚点候选降级",
        },
        "searxng_base_url": {
            "type": "string",
            "title": "SearXNG 地址",
            "description": "联网搜索服务地址（必填），如 http://localhost:8080",
        },
        "max_rounds": {
            "type": "integer",
            "default": 1,
            "minimum": 1,
            "maximum": 3,
            "title": "搜索轮次",
            "description": "1~3 轮，轮次越多覆盖越广、耗时越长",
        },
        "synthesize": {
            "type": "boolean",
            "default": True,
            "title": "合成回答",
            "description": "是否基于检索证据合成带引用的回答",
        },
    },
    "additionalProperties": False,
}

CONFIG_DEFAULTS: dict = {}

# P8：Agent 分类（chat / batch / system / adapter）
CATEGORY = "batch"
