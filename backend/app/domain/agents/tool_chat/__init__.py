"""显式启用的受控工具 Agent（不参与 general_chat 默认路由）。"""

from app.domain.agents.tool_chat.agent import MANIFEST, ToolChatAgent, create_agent

__all__ = ["MANIFEST", "ToolChatAgent", "create_agent"]
