"""tool_chat 配置 Schema；默认不开放任何工具。"""

from __future__ import annotations

CONFIG_SCHEMA: dict = {
    "type": "object",
    "title": "受控工具 Agent",
    "properties": {
        "allowed_tools": {
            "type": "array",
            "title": "允许的工具",
            "items": {"type": "string", "enum": ["http"]},
            "default": [],
        },
        "allow_private_network": {
            "type": "boolean",
            "title": "允许访问内网地址（仅服务端配置）",
            "default": False,
            "description": "只能写入管理员 Agent 配置实例；任务请求参数不能覆盖。默认阻断 loopback/私网/链路本地地址。",
        },
        "max_iterations": {"type": "integer", "minimum": 1, "maximum": 20, "default": 6},
        "max_model_calls": {"type": "integer", "minimum": 1, "maximum": 40, "default": 12},
        "max_tokens": {"type": "integer", "minimum": 0, "default": 200000},
        "max_amount": {"type": "number", "minimum": 0, "default": 0},
        "max_duration_s": {"type": "number", "minimum": 1, "maximum": 3600, "default": 600},
        "system_prompt": {"type": "string", "title": "系统提示词", "default": ""},
        "prompt_id": {"type": "string", "title": "Prompt ID", "default": ""},
        "prompt_version": {"type": "integer", "minimum": 1, "title": "Prompt 版本（留空为最新）"},
    },
    "additionalProperties": False,
}

CONFIG_DEFAULTS: dict = {
    "allowed_tools": [],
    "allow_private_network": False,
    "max_iterations": 6,
    "max_model_calls": 12,
    "max_tokens": 200000,
    "max_amount": 0,
    "max_duration_s": 600,
    "system_prompt": "",
}

CATEGORY = "chat"
