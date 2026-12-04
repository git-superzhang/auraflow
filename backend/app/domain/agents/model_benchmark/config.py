"""model_benchmark 配置 Schema（P8）。字段与 ModelBenchmarkInput 对齐。"""

from __future__ import annotations

CONFIG_SCHEMA: dict = {
    "type": "object",
    "title": "基准测试参数",
    "properties": {
        "target_models": {
            "type": "array",
            "items": {"type": "string"},
            "title": "模型列表",
            "description": "可选：角色锚点 fast/general/reasoning 或 registry key 列表；留空测 fast/general/reasoning 三个锚点",
        },
        "prompt_set": {
            "type": "string",
            "enum": ["standard", "reasoning", "code"],
            "default": "standard",
            "title": "题库",
        },
        "iterations": {
            "type": "integer",
            "default": 3,
            "minimum": 1,
            "maximum": 20,
            "title": "每题重复次数",
        },
        "timeout_s": {
            "type": "number",
            "default": 60.0,
            "minimum": 5,
            "maximum": 600,
            "title": "单次调用超时（秒）",
        },
    },
    "additionalProperties": False,
}

CONFIG_DEFAULTS: dict = {}

# P8：Agent 分类（chat / batch / system / adapter）
CATEGORY = "system"
