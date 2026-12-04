"""兼容 shim：_batch_agent_base.py（P8 重构后实现已迁移至 _sdk/_batch_base.py）。"""

from __future__ import annotations

from app.domain.agents._sdk._batch_base import BatchAgent  # noqa: F401
