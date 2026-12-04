"""持久化仓储：封装 AuraFlow 运行所需的各类读写。

本模块现为拆分后的向后兼容层，所有实现已迁入子模块：
- repo_utils:    通用工具函数 (new_id, json_dumps, json_loads)
- repo_chat:     ChatSession / ChatMessage
- repo_tasks:    Task / Run / Step / Workflow / WorkflowRun / Schedule / AgentConfig
- repo_models:   Document / Chunk / ModelProvider / ModelRegistry / CallLog / AppSetting

保持所有原有导入路径 `from app.db import repo` 不变。
"""
from __future__ import annotations

# ---- API Key / Usage / Webhook（已按领域迁入 repo_api.py） ----
from app.db.repo_api import *  # noqa: F401,F403

# ---- 拆分模块 re-export（保持向后兼容） ----
from app.db.repo_chat import *  # noqa: F401,F403
from app.db.repo_models import *  # noqa: F401,F403
from app.db.repo_tasks import *  # noqa: F401,F403
from app.db.repo_utils import *  # noqa: F401,F403
