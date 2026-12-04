"""reindex_vectors 配置 Schema（P8）。字段与 ReindexVectorsInput 对齐。"""

from __future__ import annotations

CONFIG_SCHEMA: dict = {
    "type": "object",
    "title": "向量化重嵌入参数",
    "properties": {
        "model": {
            "type": "string",
            "title": "Embedding 模型",
            "description": "可选：角色锚点 embedding 或 registry key；留空使用 embedding，主模型不可用时自动按锚点候选降级",
        },
        "scope": {
            "type": "string",
            "enum": ["all", "model_mismatch"],
            "default": "all",
            "title": "重嵌入范围（兼容字段）",
            "description": "为避免新旧向量混用，两种取值当前都执行全部 chunks；不支持只提交部分文档",
        },
    },
    "additionalProperties": False,
}

CONFIG_DEFAULTS: dict = {}

# P8：Agent 分类（chat / batch / system / adapter）
CATEGORY = "system"
