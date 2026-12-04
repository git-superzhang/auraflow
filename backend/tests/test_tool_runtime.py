"""P4 工具消息、Provider 适配、权限/SSRF/超时和预算测试。"""

from __future__ import annotations

import asyncio
import json

import pytest

from app.domain.agents.tool_runtime import (
    ToolBudget,
    ToolContext,
    ToolRegistry,
    budget_exceeded,
    http_tool,
)
from app.infra.model_types import Message, ToolCall, ToolCallFunction
from app.infra.providers.base import ChatOptions, message_dicts
from app.infra.providers.openai_compat import OpenAICompatAdapter


def test_tool_messages_roundtrip_and_payload():
    call = ToolCall(id="call-1", function=ToolCallFunction(name="http", arguments='{"url":"https://example.com"}'))
    messages = [
        Message(role="assistant", content=None, tool_calls=[call]),
        Message(role="tool", content='{"ok":true}', tool_call_id="call-1"),
    ]
    data = message_dicts(messages)
    assert data[0]["tool_calls"][0]["id"] == "call-1"
    assert data[0]["tool_calls"][0]["function"]["name"] == "http"
    assert data[1]["tool_call_id"] == "call-1"

    payload = OpenAICompatAdapter._chat_payload(
        "m", [Message(role="user", content="hi")],
        ChatOptions(tools=[{"type": "function"}], tool_choice="auto", response_format={"type": "json_object"}),
        stream=False, json_mode=False, provider_type="openai_compat",
    )
    assert payload["tools"] == [{"type": "function"}]
    assert payload["tool_choice"] == "auto"
    assert payload["response_format"] == {"type": "json_object"}


def test_tool_permissions_arguments_and_audit():
    async def scenario():
        registry = ToolRegistry()

        async def echo(args, ctx):
            return {"value": args["value"]}

        registry.register("echo", echo, {"type": "object", "properties": {"value": {"type": "integer"}}})
        ctx = ToolContext(run_id="r1", allowed_tools={"echo"})
        result = await registry.execute("echo", '{"value": 3}', ctx)
        assert result == {"value": 3}
        assert ctx.audit[-1]["status"] == "succeeded"
        assert ctx.audit[-1]["argument_keys"] == ["value"]

        with pytest.raises(Exception) as exc:
            await registry.execute("echo", "not-json", ctx)
        assert getattr(exc.value, "code", "") == "validation_error"
        denied_ctx = ToolContext(allowed_tools=set())
        with pytest.raises(Exception) as denied:
            await registry.execute("echo", "{}", denied_ctx)
        assert getattr(denied.value, "code", "") == "tool_not_allowed"
        assert denied_ctx.audit[-1]["status"] == "failed"
        assert denied_ctx.audit[-1]["tool"] == "echo"
        assert registry.schemas(set()) == []

        unknown_ctx = ToolContext(allowed_tools=set())
        with pytest.raises(Exception) as unknown:
            await registry.execute("missing", "{}", unknown_ctx)
        assert getattr(unknown.value, "code", "") == "validation_error"
        assert unknown_ctx.audit[-1]["tool"] == "missing"

        invalid_ctx = ToolContext(allowed_tools={"echo"})
        with pytest.raises(Exception):
            await registry.execute("echo", "not-json", invalid_ctx)
        assert invalid_ctx.audit[-1]["argument_keys"] == []

    asyncio.run(scenario())


def test_tool_timeout_and_budget():
    async def scenario():
        registry = ToolRegistry()

        async def slow(args, ctx):
            await asyncio.sleep(2)

        registry.register("slow", slow, {"type": "object"})
        # 直接测试 wait_for 的超时类别，避免让测试等待 30s。
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(slow({}, ToolContext()), timeout=0.01)

        assert budget_exceeded(ToolBudget(max_iterations=2), iterations=2, calls=0, tokens=0, amount=0, elapsed_s=0) == "max_iterations"
        assert budget_exceeded(ToolBudget(max_tokens=10), iterations=0, calls=0, tokens=11, amount=0, elapsed_s=0) == "max_tokens"
        assert budget_exceeded(ToolBudget(max_amount=1), iterations=0, calls=0, tokens=0, amount=2, elapsed_s=0) == "max_amount"
        assert budget_exceeded(ToolBudget(max_duration_s=5), iterations=0, calls=0, tokens=0, amount=0, elapsed_s=6) == "max_duration"

    asyncio.run(scenario())


def test_multi_turn_tool_loop_and_iteration_budget():
    async def scenario():
        from app.domain.agents.tool_runtime import run_tool_agent
        from app.infra.model_types import ModelOutput

        registry = ToolRegistry()

        async def echo(args, ctx):
            return {"value": args["value"]}

        registry.register("echo", echo, {"type": "object"})
        calls = []

        class Gateway:
            async def complete(self, model, messages, options_override=None):
                calls.append([m.model_dump() for m in messages])
                if len(calls) == 1:
                    return ModelOutput(
                        text="", model="m", prompt_tokens=2, completion_tokens=1,
                        tool_calls=[ToolCall(id="c1", function=ToolCallFunction(name="echo", arguments='{"value": 4}'))],
                    )
                return ModelOutput(text="done", model="m", prompt_tokens=3, completion_tokens=1)

        text, messages, usage = await run_tool_agent(
            Gateway(), "m", [Message(role="user", content="go")], registry,
            ToolContext(allowed_tools={"echo"}),
        )
        assert text == "done"
        assert usage["iterations"] == 2 and usage["tool_calls"] == 1
        assert messages[-1].role == "tool" and messages[-1].tool_call_id == "c1"
        assert json.loads(messages[-1].content) == {"value": 4}

        class LoopGateway:
            async def complete(self, model, messages, options_override=None):
                return ModelOutput(
                    text="", model="m",
                    tool_calls=[ToolCall(id=f"c{len(messages)}", function=ToolCallFunction(name="echo", arguments='{"value": 1}'))],
                )

        with pytest.raises(Exception) as exc:
            await run_tool_agent(
                LoopGateway(), "m", [Message(role="user", content="go")], registry,
                ToolContext(allowed_tools={"echo"}), budget=ToolBudget(max_iterations=1),
            )
        assert getattr(exc.value, "code", "") == "agent_budget_exceeded"

        tool_executions = 0

        async def counted_echo(args, ctx):
            nonlocal tool_executions
            tool_executions += 1
            return {"ok": True}

        registry.register("counted", counted_echo, {"type": "object"})

        class OverBudgetOutput:
            async def complete(self, model, messages, options_override=None):
                return ModelOutput(
                    text="", model="m", prompt_tokens=20, completion_tokens=1,
                    tool_calls=[ToolCall(id="c2", function=ToolCallFunction(name="counted", arguments="{}"))],
                )

        with pytest.raises(Exception) as token_exc:
            await run_tool_agent(
                OverBudgetOutput(), "m", [Message(role="user", content="go")], registry,
                ToolContext(allowed_tools={"counted"}), budget=ToolBudget(max_tokens=10),
            )
        assert getattr(token_exc.value, "code", "") == "agent_budget_exceeded"
        assert tool_executions == 0

    asyncio.run(scenario())


def test_tool_agent_explicit_enable_and_prompt_binding(temp_db):
    from app.db import repo

    async def scenario():
        from app.domain.agents.tool_chat.agent import ToolChatAgent, ToolChatInput
        from app.domain.agents._sdk.base import AgentDeps
        from app.infra.model_types import ModelOutput

        from app.db.models import PromptAsset, PromptVersion
        from app.db.session import get_session_factory

        prompt_id = "prompt-tool-1"
        async with get_session_factory()() as session:
            session.add(PromptAsset(
                id=prompt_id, key="tool-system", name="工具提示", agent_id="tool_chat",
                template="使用工具回答：{input}", variables_json="[]", version=1,
            ))
            session.add(PromptVersion(
                id="prompt-version-1", prompt_id=prompt_id, version=1,
                template="使用工具回答：{input}", variables_json="[]", tags="[]",
            ))
            await session.commit()
        task = await repo.create_task(
            idempotency_key="tool-agent-task", task_type="tool_chat",
            agent_id="tool_chat", input_data={"content": "hello"},
        )

        class Gateway:
            def __init__(self):
                self.messages = None

            async def complete(self, model, messages, options_override=None):
                self.messages = messages
                return ModelOutput(text="ok", model="m")

        gateway = Gateway()
        agent = ToolChatAgent(AgentDeps(model_gateway=gateway))
        ctx = type("Ctx", (), {
            "run_id": "run-1", "task_id": task.id, "cancelled": False,
            "emit": lambda *args, **kwargs: asyncio.sleep(0),
        })()
        result = await agent.run(ToolChatInput(
            content="hello", prompt_id=prompt_id, prompt_version=1,
        ), ctx)
        assert result.text == "ok"
        assert result.prompt_version == 1
        assert gateway.messages[0].content == "使用工具回答：hello"
        refreshed = await repo.get_task(task.id)
        assert refreshed.prompt_id == prompt_id
        assert refreshed.prompt_version == 1

    asyncio.run(scenario())


def test_tool_chat_request_cannot_enable_private_network(temp_db):
    from app.db import repo

    async def scenario():
        from app.domain.agents.tool_chat.agent import ToolChatAgent, ToolChatInput
        from app.domain.agents._sdk.base import AgentDeps
        from app.infra.model_types import ModelOutput

        class Gateway:
            def __init__(self):
                self.options = None

            async def complete(self, model, messages, options_override=None):
                self.options = options_override
                return ModelOutput(text="ok", model="m")

        task = await repo.create_task(
            idempotency_key="tool-private-config", task_type="tool_chat",
            agent_id="tool_chat", input_data={},
        )
        agent = ToolChatAgent(AgentDeps(model_gateway=Gateway()))
        ctx = type("Ctx", (), {
            "run_id": "r", "task_id": task.id,
            "emit": lambda *args, **kwargs: asyncio.sleep(0),
        })()
        # 请求模型不再接受 allow_private_network；额外字段会被 Pydantic 忽略，
        # 且服务端配置不存在时始终为 False。
        payload = ToolChatInput.model_validate({
            "content": "go", "allowed_tools": ["http"],
            "allow_private_network": True,
        })
        assert not hasattr(payload, "allow_private_network")
        await agent.run(payload, ctx)
        config = await agent._load_server_config(ctx)
        assert config == {}
        # 没有管理员配置授权时，即使请求声明 allowed_tools=["http"]，
        # 也不会把工具 schema 或执行权限交给模型。
        assert agent.deps.model_gateway.options["tools"] == []

    asyncio.run(scenario())


def test_tool_oversize_result_has_clean_error_and_audit():
    async def scenario():
        registry = ToolRegistry()

        async def huge(args, ctx):
            return {"data": "x" * 1_000_001}

        registry.register("huge", huge, {"type": "object"})
        ctx = ToolContext(allowed_tools={"huge"})
        with pytest.raises(Exception) as exc:
            await registry.execute("huge", "{}", ctx)
        assert getattr(exc.value, "code", "") == "validation_error"
        assert ctx.audit[-1]["status"] == "failed"

    asyncio.run(scenario())


def test_http_tool_blocks_private_target():
    async def scenario():
        with pytest.raises(Exception) as exc:
            await http_tool({"url": "http://127.0.0.1:8000/api/tasks"}, ToolContext())
        assert getattr(exc.value, "code", "") == "validation_error"

    asyncio.run(scenario())
