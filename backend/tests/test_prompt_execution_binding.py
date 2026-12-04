"""general_chat 执行链的可选 Prompt 版本绑定。"""

from __future__ import annotations

import asyncio

from app.db import repo
from app.db.models import PromptAsset, PromptVersion
from app.db.session import get_session_factory
from app.domain.agents.general_chat.agent import ChatInput, GeneralChatAgent


def test_general_chat_binds_selected_prompt_version(temp_db):
    async def scenario():
        prompt_id = "prompt-general-1"
        async with get_session_factory()() as session:
            session.add(PromptAsset(
                id=prompt_id, key="general-system", name="通用提示",
                agent_id="general_chat", template="v1 {input}", variables_json="[]", version=2,
            ))
            session.add_all([
                PromptVersion(
                    id="pv-general-1", prompt_id=prompt_id, version=1,
                    template="v1 {input}", variables_json="[]", tags="[]",
                ),
                PromptVersion(
                    id="pv-general-2", prompt_id=prompt_id, version=2,
                    template="v2 {input}", variables_json="[]", tags="[]",
                ),
            ])
            await session.commit()
        task = await repo.create_task(
            idempotency_key="general-prompt-task", task_type="general_chat",
            agent_id="general_chat", input_data={},
        )

        class Decision:
            async def decide(self, *args, **kwargs):
                class Result:
                    need_search = False
                    label = "chat"
                    confidence = 0.9
                    reason = "test"
                    source = "test"
                    rewritten_queries = []
                return Result()

        class Gateway:
            def __init__(self):
                self.messages = None

            async def stream(self, model, messages, options_override=None):
                self.messages = messages

                class Delta:
                    delta = "ok"
                    thinking = ""

                yield Delta()

        agent = GeneralChatAgent.__new__(GeneralChatAgent)
        agent.decision_service = Decision()
        agent.deps = type("Deps", (), {"model_gateway": Gateway()})()

        class Ctx:
            run_id = "run-prompt"
            task_id = task.id
            cancelled = False

            async def emit(self, *args, **kwargs):
                return None

        smuggled = ChatInput.model_validate({
            "content": "hello", "search_mode": "none",
            "_prompt_template": "caller controlled",
        })
        assert smuggled._prompt_template is None

        payload = ChatInput(
            content="hello", search_mode="none", prompt_id=prompt_id, prompt_version=1
        )
        events = []
        async for event in agent.run_stream(payload, Ctx()):
            events.append(event)
        assert events[-1]["event_type"] == "run_completed"
        assert agent.deps.model_gateway.messages[0].content == "v1 hello"
        refreshed = await repo.get_task(task.id)
        assert refreshed.prompt_id == prompt_id and refreshed.prompt_version == 1

        latest_payload = ChatInput(content="hello", prompt_id=prompt_id)
        await agent._bind_prompt(latest_payload, Ctx())
        assert latest_payload.prompt_version == 2

    asyncio.run(scenario())
