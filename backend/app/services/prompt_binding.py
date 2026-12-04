"""共享的 Prompt 版本绑定工具。

将 general_chat / tool_chat 中重复的 PromptVersion 查询逻辑抽成独立函数，
供其他需要 Prompt 模板的 agent（doc_digest, document, batch_label, batch_translate 等）复用。
"""

from __future__ import annotations


async def resolve_prompt(
    prompt_id: str | None,
    prompt_version: int | None = None,
) -> tuple[str | None, int | None, str]:
    """解析 PromptVersion，返回 (prompt_id, prompt_version, template)。

    - prompt_id 为 None 时返回 (None, None, "")，不查库。
    - prompt_id 指定但找不到时抛出 ApiError("not_found")。
    - prompt_version 为 None 时自动取最新版本（version DESC LIMIT 1）。
    """
    if not prompt_id:
        return None, None, ""

    from sqlalchemy import select

    from app.api.errors import ApiError
    from app.db.models import PromptVersion
    from app.db.session import get_session_factory

    async with get_session_factory()() as session:
        statement = select(PromptVersion).where(PromptVersion.prompt_id == prompt_id)
        if prompt_version is not None:
            statement = statement.where(PromptVersion.version == prompt_version)
        else:
            statement = statement.order_by(PromptVersion.version.desc()).limit(1)
        row = (await session.execute(statement)).scalar_one_or_none()

    if row is None:
        raise ApiError("not_found", message="指定的 Prompt 版本不存在")

    return prompt_id, int(row.version), row.template
