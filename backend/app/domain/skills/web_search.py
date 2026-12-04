"""WebSearchSkill：联网搜索技能（P7 §8）。

通用对话 Agent 与 web_search Agent 共用的联网能力封装。
"""

from __future__ import annotations

from app.domain.skills import WebSearchResult, WebSearchSkill

__all__ = ["WebSearchSkill", "WebSearchResult"]
