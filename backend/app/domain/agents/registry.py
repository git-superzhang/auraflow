"""兼容 shim：registry.py（P8 重构后实现已迁移至 _sdk/registry.py）。"""

from __future__ import annotations

from app.domain.agents._sdk.registry import AgentRegistry, UnknownAgentError  # noqa: F401
