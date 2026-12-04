"""仓储层通用工具函数：ID 生成、JSON 序列化等。

被 repo_chat / repo_tasks / repo_models 等拆分模块共享，避免循环导入。
"""
from __future__ import annotations

import json
import uuid
from typing import Any


def new_id() -> str:
    """生成 UUID4 hex（32 位小写）。"""
    return uuid.uuid4().hex


def json_dumps(value: Any) -> str:
    """统一 JSON 序列化（保留中文）。"""
    return json.dumps(value, ensure_ascii=False)


def json_loads(text: str | None, default: Any) -> Any:
    if not text:
        return default
    try:
        return json.loads(text)
    except ValueError:
        return default
