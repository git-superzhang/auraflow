"""http_agent 配置 Schema（P8）。字段与 HttpAgentInput 对齐。"""

from __future__ import annotations

CONFIG_SCHEMA: dict = {
    "type": "object",
    "title": "HTTP 适配参数",
    "properties": {
        "endpoint": {
            "type": "string",
            "title": "服务地址",
            "description": "远端 Agent 执行 URL（必填）；步骤输入中的 endpoint 优先级更高",
        },
        "auth_token": {
            "type": "string",
            "title": "鉴权 Token",
            "description": "可选，作为 Authorization: Bearer 发送",
        },
        "timeout_s": {
            "type": "number",
            "default": 120.0,
            "minimum": 1,
            "maximum": 600,
            "title": "请求超时（秒）",
        },
    },
    "additionalProperties": False,
}

CONFIG_DEFAULTS: dict = {}

# P8：Agent 分类（chat / batch / system / adapter）
CATEGORY = "adapter"
