"""P8 验收：任务队列插队/快照 + 轻量编排（Orchestrator）。"""

from __future__ import annotations

import asyncio
import time

import pytest
from fastapi.testclient import TestClient

from app.api.security import hash_password
from app.config import get_config
from app.db import repo
from app.domain.runtime.task_queue import TaskQueue
from app.infra.event_emitter import DbEventEmitter
from app.main import app
from app.schemas.task import TaskCreateRequest
from app.services.orchestrator import (
    Orchestrator,
    build_step_input,
    check_condition,
    resolve_path,
)
from app.services.task import TaskService


@pytest.fixture
def client(temp_db: None) -> TestClient:
    cfg = get_config()
    original_hash = cfg.admin_password_hash
    cfg.admin_password_hash = hash_password("secret")
    with TestClient(app) as test_client:
        yield test_client
    cfg.admin_password_hash = original_hash


def auth_headers(client: TestClient) -> dict[str, str]:
    response = client.post(
        "/api/auth/login", json={"username": "admin", "password": "secret"}
    )
    assert response.status_code == 200
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


# ---- TaskQueue：快照 / 插队 / 摘除 ----


def test_task_queue_snapshot_jump_remove() -> None:
    async def scenario() -> None:
        queue = TaskQueue()
        await queue.enqueue("t1", "background", 0)
        await queue.enqueue("t2", "background", 5)
        await queue.enqueue("t3", "interactive", 0)

        snap = queue.snapshot()
        assert [i["task_id"] for i in snap] == ["t3", "t1", "t2"]
        assert snap[0]["position"] == 1
        assert snap[1]["tier"] == "background"
        assert snap[1]["waiting_s"] is not None

        # 插队到 background 队首（interactive 之前 tier 不受影响）
        new_priority = await queue.jump("t2")
        assert new_priority == -1
        assert [i["task_id"] for i in queue.snapshot()] == ["t3", "t2", "t1"]

        assert await queue.remove("t1") is True
        assert await queue.remove("t1") is False
        assert [i["task_id"] for i in queue.snapshot()] == ["t3", "t2"]

        # 不在队列的任务不可插队
        assert await queue.jump("nope") is None
        assert await queue.dequeue() == "t3"
        assert await queue.dequeue() == "t2"
        assert queue.snapshot() == []

    asyncio.run(scenario())


def test_task_queue_reenqueue_dedupes() -> None:
    async def scenario() -> None:
        queue = TaskQueue()
        await queue.enqueue("a", "background", 0)
        await queue.enqueue("a", "background", 3)  # 重复入队应替换旧条目
        assert await queue.size() == 1
        assert queue.snapshot()[0]["priority"] == 3

    asyncio.run(scenario())


# ---- TaskService：jump / update_priority / cancel 同步队列 ----


def test_task_service_queue_ops(temp_db: None) -> None:
    async def scenario() -> None:
        from app.domain.agents import create_registry
        from app.domain.runtime.scheduler import Scheduler
        from app.domain.runtime.worker import Worker

        queue = TaskQueue()
        registry = create_registry()
        worker = Worker(queue, registry, None, DbEventEmitter())
        service = TaskService(
            queue=queue, scheduler=Scheduler(queue), registry=registry, worker=worker
        )
        s1, _ = await service.create(
            TaskCreateRequest(agent_id="general_chat", input={"content": "1"})
        )
        s2, _ = await service.create(
            TaskCreateRequest(agent_id="general_chat", input={"content": "2"})
        )
        ids = [i["task_id"] for i in queue.snapshot()]
        assert ids == [s1["task_id"], s2["task_id"]]

        jumped = await service.jump(s2["task_id"])
        assert jumped["moved"] is True
        assert [i["task_id"] for i in queue.snapshot()] == [s2["task_id"], s1["task_id"]]

        patched = await service.update_priority(s1["task_id"], -10)
        assert patched["requeued"] is True
        assert [i["task_id"] for i in queue.snapshot()] == [s1["task_id"], s2["task_id"]]

        # 取消排队任务：队列同步摘除
        await service.cancel(s2["task_id"])
        assert [i["task_id"] for i in queue.snapshot()] == [s1["task_id"]]

    asyncio.run(scenario())


def test_delete_task_cascades_related_rows(temp_db: None, tmp_path) -> None:
    """删除任务时级联清理 Run/Step/Checkpoint/Artifact/事件/批处理台账并置空编排引用。"""
    from app.db.models import BatchItem, EventRecord
    from app.db.session import get_session_factory
    from app.infra.stores.artifact_store import FileArtifactStore

    async def scenario() -> None:
        workflow = await repo.create_workflow(key="wf-delete", name="删除测试")
        wf_run = await repo.create_workflow_run(
            workflow_id=workflow.id, workflow_name="删除测试", input_data={}
        )
        task = await repo.create_task(
            idempotency_key="delete-cascade",
            task_type="general_chat",
            agent_id="general_chat",
            input_data={},
            tier="background",
            status="cancelled",
            workflow_id=workflow.id,
            step_seq=1,
        )
        await repo.update_workflow_run(
            wf_run.id, steps_json=repo.json_dumps([{"seq": 1, "task_id": task.id}])
        )
        run = await repo.create_run(
            task_id=task.id,
            agent_id="general_chat",
            agent_version="1.0.0",
            model_profile=None,
            input_data={},
            timeout_s=60,
        )
        await repo.create_step(run.id, "step-1", 1)
        await repo.save_checkpoint(run.id, "step-1", {"x": 1})
        store = FileArtifactStore(tmp_path / "artifacts")
        artifact = await store.save(run.id, "file", b"payload", {})

        event = EventRecord(
            id=repo.new_id(),
            scope="run",
            scope_id=run.id,
            event_type="run_started",
            seq=1,
            payload="{}",
            created_at=repo.utcnow_iso(),
        )
        batch_item = BatchItem(
            id=repo.new_id(),
            task_id=task.id,
            item_key="item-1",
            status="done",
            created_at=repo.utcnow_iso(),
            updated_at=repo.utcnow_iso(),
        )
        async with get_session_factory()() as session:
            session.add_all([event, batch_item])
            await session.commit()

        result = await repo.delete_task(task.id)
        assert result["run_ids"] == [run.id]
        assert result["artifact_paths"] == [artifact.storage_path]
        assert await repo.get_task(task.id) is None
        assert await repo.list_runs_for_task(task.id) == []
        assert await repo.list_steps(run.id) == []
        assert await repo.load_checkpoint(run.id) is None
        async with get_session_factory()() as session:
            assert await session.get(EventRecord, event.id) is None
            assert await session.get(BatchItem, batch_item.id) is None

        refreshed = await repo.get_workflow_run(wf_run.id)
        assert refreshed is not None
        steps = repo.json_loads(refreshed.steps_json, [])
        assert steps[0]["task_id"] is None

    asyncio.run(scenario())


# ---- 数据映射 / 条件（纯函数） ----


def test_resolve_path_and_condition() -> None:
    context = {
        "input": {"query": "hello", "nested": {"a": [10, 20]}},
        "steps": {
            "0": {"output": {"ok": True, "text": "res"}, "status": "completed"},
        },
        "prev_output": {"ok": True, "text": "res"},
    }
    assert resolve_path(context, "$.input.query") == "hello"
    assert resolve_path(context, "$.input.nested.a.1") == 20
    assert resolve_path(context, "$.steps.0.output.text") == "res"
    assert resolve_path(context, "$.steps.9.output.text") is None
    assert resolve_path(context, "$.prev.output.ok") is True
    assert resolve_path(context, "literal") == "literal"

    assert build_step_input(context, {"q": "$.input.query", "n": 5}) == {"q": "hello", "n": 5}
    assert check_condition(context, {"$.steps.0.output.ok": True}) is True
    assert check_condition(context, {"$.steps.0.output.ok": False}) is False
    assert check_condition(context, {}) is True


# ---- Orchestrator：顺序执行 / 映射 / 条件 / 失败策略 ----


class _StubTaskService:
    """即时完成的假任务服务：按 step_seq 返回预置输出或失败。"""

    def __init__(self, outputs: dict[int, dict | None]) -> None:
        self.outputs = outputs
        self.created: list[dict] = []

    async def create(
        self,
        payload: TaskCreateRequest,
        *,
        workflow_id=None,
        step_seq=None,
        model_overrides=None,
        api_key_id=None,
    ) -> tuple[dict, bool]:
        self.created.append(
            {
                "agent_id": payload.agent_id,
                "input": payload.input,
                "step_seq": step_seq,
                "model_overrides": model_overrides,
                "api_key_id": api_key_id,
            }
        )
        task = await repo.create_task(
            idempotency_key=repo.new_id(),
            task_type=payload.agent_id,
            agent_id=payload.agent_id,
            input_data=payload.input,
            tier="background",
            workflow_id=workflow_id,
            step_seq=step_seq,
            api_key_id=api_key_id,
        )
        run = await repo.create_run(
            task_id=task.id,
            agent_id=payload.agent_id,
            agent_version="test",
            model_profile=None,
            input_data=payload.input,
            timeout_s=600,
        )
        output = self.outputs.get(step_seq if step_seq is not None else -1)
        if output is None:
            await repo.update_run(run.id, status="failed", error_type="agent_error")
            await repo.update_task(task.id, status="failed", finished_at=repo.utcnow_iso())
        else:
            await repo.update_run(
                run.id, status="succeeded", output_json=repo.json_dumps(output)
            )
            await repo.update_task(task.id, status="completed", finished_at=repo.utcnow_iso())
        return {"task_id": task.id}, True

    async def cancel(self, task_id: str) -> dict:
        return {"task_id": task_id, "status": "cancelled"}


async def _await_run(orchestrator: Orchestrator, run_id: str) -> dict:
    deadline = time.time() + 5.0
    while time.time() < deadline:
        state = await orchestrator.get_run(run_id)
        if state and state.get("finished_at"):
            return state
        await asyncio.sleep(0.01)
    raise AssertionError("编排链未在时限内结束")


def test_public_workflow_propagates_api_key_to_child_tasks(temp_db: None) -> None:
    """公共 Workflow 的每个子 Task 必须继承 Key，供候选白名单和成本归因使用。"""

    async def scenario() -> None:
        workflow = await repo.create_workflow(key="wf-key-scope", name="Key 链")
        await repo.replace_workflow_steps(
            workflow.id, [{"seq": 0, "agent_id": "general_chat"}]
        )
        stub = _StubTaskService({0: {"ok": True}})
        orchestrator = Orchestrator(stub, poll_interval_s=0.01)  # type: ignore[arg-type]
        started = await orchestrator.run(
            workflow.id, {"content": "hello"}, api_key_id="key-public-1"
        )
        state = await _await_run(orchestrator, started["run_id"])
        assert state["status"] == "completed"
        assert stub.created[0]["api_key_id"] == "key-public-1"
        steps = await repo.list_step_runs(started["run_id"])
        child = await repo.get_task(steps[0].task_id)
        assert child is not None and child.api_key_id == "key-public-1"

    asyncio.run(scenario())


def test_orchestrator_chain_success_with_mapping(temp_db: None) -> None:
    async def scenario() -> None:
        workflow = await repo.create_workflow(key="wf-map", name="映射链")
        await repo.replace_workflow_steps(
            workflow.id,
            [
                {
                    "seq": 0,
                    "agent_id": "http_agent",
                    "input_map": {"url": "$.input.target"},
                },
                {
                    "seq": 1,
                    "agent_id": "web_search",
                    "condition": {"$.steps.0.output.ok": True},
                    "input_map": {"query": "$.steps.0.output.text"},
                },
            ],
        )
        stub = _StubTaskService({0: {"ok": True, "text": "res"}, 1: {"summary": "done"}})
        orchestrator = Orchestrator(stub, poll_interval_s=0.01)  # type: ignore[arg-type]
        started = await orchestrator.run(workflow.id, {"target": "http://x"})
        state = await _await_run(orchestrator, started["run_id"])

        assert state["status"] == "completed"
        assert [c["step_seq"] for c in stub.created] == [0, 1]
        assert stub.created[0]["input"] == {"url": "http://x"}
        assert stub.created[1]["input"] == {"query": "res"}

    asyncio.run(scenario())


def test_orchestrator_passthrough_without_input_map(temp_db: None) -> None:
    """未配置 input_map：首步透传编排输入，后续步透传上一步输出。"""

    async def scenario() -> None:
        workflow = await repo.create_workflow(key="wf-passthrough", name="透传链")
        await repo.replace_workflow_steps(
            workflow.id,
            [
                {"seq": 0, "agent_id": "http_agent", "input_map": {}},
                {"seq": 1, "agent_id": "web_search", "input_map": {}},
            ],
        )
        stub = _StubTaskService({0: {"text": "上游结果"}, 1: {"ok": True}})
        orchestrator = Orchestrator(stub, poll_interval_s=0.01)  # type: ignore[arg-type]
        started = await orchestrator.run(workflow.id, {"queries": ["测试"]})
        state = await _await_run(orchestrator, started["run_id"])

        assert state["status"] == "completed"
        assert stub.created[0]["input"] == {"queries": ["测试"]}
        assert stub.created[1]["input"] == {"text": "上游结果"}

    asyncio.run(scenario())


def test_orchestrator_failure_stop_and_condition_skip(temp_db: None) -> None:
    async def scenario() -> None:
        # on_failure=stop：第一步失败即终止
        wf_stop = await repo.create_workflow(key="wf-stop", name="失败停止")
        await repo.replace_workflow_steps(
            wf_stop.id,
            [
                {"seq": 0, "agent_id": "http_agent"},
                {"seq": 1, "agent_id": "web_search"},
            ],
        )
        stub = _StubTaskService({0: None})
        orchestrator = Orchestrator(stub, poll_interval_s=0.01)  # type: ignore[arg-type]
        started = await orchestrator.run(wf_stop.id, {})
        state = await _await_run(orchestrator, started["run_id"])
        assert state["status"] == "failed"
        assert [c["step_seq"] for c in stub.created] == [0]

        # condition 不满足：跳过第二步
        wf_cond = await repo.create_workflow(key="wf-cond", name="条件跳过")
        await repo.replace_workflow_steps(
            wf_cond.id,
            [
                {"seq": 0, "agent_id": "http_agent"},
                {
                    "seq": 1,
                    "agent_id": "web_search",
                    "condition": {"$.steps.0.output.ok": True},
                },
            ],
        )
        stub2 = _StubTaskService({0: {"ok": False}})
        orchestrator2 = Orchestrator(stub2, poll_interval_s=0.01)  # type: ignore[arg-type]
        started2 = await orchestrator2.run(wf_cond.id, {})
        state2 = await _await_run(orchestrator2, started2["run_id"])
        assert state2["status"] == "completed"
        assert [c["step_seq"] for c in stub2.created] == [0]
        assert state2["steps"][1]["status"] == "skipped"

    asyncio.run(scenario())


def test_orchestrator_step_params_and_model_overrides(temp_db: None) -> None:
    async def scenario() -> None:
        workflow = await repo.create_workflow(key="wf-params", name="参数覆盖")
        await repo.replace_workflow_steps(
            workflow.id,
            [
                {
                    "seq": 0,
                    "agent_id": "http_agent",
                    "params": {"url": "from-step", "n": 2},
                    "input_map": {"url": "$.input.target"},
                    "model_overrides": {"chat": "cloud-x"},
                }
            ],
        )
        stub = _StubTaskService({0: {"ok": True}})
        orchestrator = Orchestrator(stub, poll_interval_s=0.01)  # type: ignore[arg-type]
        started = await orchestrator.run(workflow.id, {"target": "from-input"})
        state = await _await_run(orchestrator, started["run_id"])

        assert state["status"] == "completed"
        # 合并顺序：config params → 步骤 params → input_map（None 不覆盖）
        assert stub.created[0]["input"] == {"url": "from-input", "n": 2}
        assert stub.created[0]["model_overrides"] == {"chat": "cloud-x"}

    asyncio.run(scenario())


def test_orchestrator_python_step_feeds_next_step(temp_db: None) -> None:
    """python 步骤不创建任务，其输出可被后续 Agent 步骤映射引用。"""

    async def scenario() -> None:
        workflow = await repo.create_workflow(key="wf-py", name="Python 步骤链")
        await repo.replace_workflow_steps(
            workflow.id,
            [
                {
                    "seq": 0,
                    "step_type": "python",
                    "code": 'result = {"query": input["q"], "n": len(input["q"])}',
                },
                {
                    "seq": 1,
                    "agent_id": "http_agent",
                    "input_map": {"text": "$.steps.0.output.query"},
                },
            ],
        )
        stub = _StubTaskService({1: {"ok": True}})
        orchestrator = Orchestrator(stub, poll_interval_s=0.01)  # type: ignore[arg-type]
        started = await orchestrator.run(workflow.id, {"q": "hello"})
        state = await _await_run(orchestrator, started["run_id"])

        assert state["status"] == "completed"
        assert state["steps"][0]["step_type"] == "python"
        assert state["steps"][0]["status"] == "succeeded"
        assert state["steps"][0]["task_id"] is None
        assert [c["step_seq"] for c in stub.created] == [1]
        assert stub.created[0]["input"] == {"text": "hello"}

    asyncio.run(scenario())


def test_orchestrator_python_step_failure_policies(temp_db: None) -> None:
    async def scenario() -> None:
        # stop：python 抛错即终止
        wf_stop = await repo.create_workflow(key="wf-py-stop", name="Python 失败停止")
        await repo.replace_workflow_steps(
            wf_stop.id,
            [
                {"seq": 0, "step_type": "python", "code": "raise ValueError('boom')"},
                {"seq": 1, "agent_id": "http_agent"},
            ],
        )
        stub = _StubTaskService({1: {"ok": True}})
        orchestrator = Orchestrator(stub, poll_interval_s=0.01)  # type: ignore[arg-type]
        started = await orchestrator.run(wf_stop.id, {})
        state = await _await_run(orchestrator, started["run_id"])

        assert state["status"] == "failed"
        assert "boom" in (state["error"] or "")
        assert state["steps"][0]["status"] == "failed"
        assert stub.created == []

        # continue：失败步继续，后续 Agent 步骤正常执行
        wf_continue = await repo.create_workflow(
            key="wf-py-continue", name="Python 失败继续", on_failure="continue"
        )
        await repo.replace_workflow_steps(
            wf_continue.id,
            [
                {"seq": 0, "step_type": "python", "code": "raise ValueError('boom')"},
                {"seq": 1, "agent_id": "http_agent", "input_map": {}},
            ],
        )
        stub2 = _StubTaskService({1: {"ok": True}})
        orchestrator2 = Orchestrator(stub2, poll_interval_s=0.01)  # type: ignore[arg-type]
        started2 = await orchestrator2.run(wf_continue.id, {})
        state2 = await _await_run(orchestrator2, started2["run_id"])

        assert state2["status"] == "completed"
        assert state2["steps"][0]["status"] == "failed"
        assert state2["steps"][1]["status"] == "succeeded"
        assert [c["step_seq"] for c in stub2.created] == [1]

    asyncio.run(scenario())


def test_workflow_run_persisted_across_instances(temp_db: None) -> None:
    async def scenario() -> None:
        workflow = await repo.create_workflow(key="wf-persist", name="持久化链")
        await repo.replace_workflow_steps(
            workflow.id, [{"seq": 0, "agent_id": "http_agent"}]
        )
        stub = _StubTaskService({0: {"ok": True}})
        orchestrator = Orchestrator(stub, poll_interval_s=0.01)  # type: ignore[arg-type]
        started = await orchestrator.run(workflow.id, {"x": 1})
        await _await_run(orchestrator, started["run_id"])

        # 模拟进程重启：全新实例仍能读到落库的运行历史
        fresh = Orchestrator(stub, poll_interval_s=0.01)  # type: ignore[arg-type]
        state = await fresh.get_run(started["run_id"])
        assert state is not None
        assert state["status"] == "completed"
        assert state["workflow_name"] == "持久化链"
        assert state["input"] == {"x": 1}
        assert state["steps"][0]["status"] == "succeeded"
        assert isinstance(state["started_at"], float)
        assert isinstance(state["finished_at"], float)

        runs = await fresh.list_runs(workflow.id)
        assert [run["run_id"] for run in runs] == [started["run_id"]]

    asyncio.run(scenario())


def test_fail_stale_workflow_runs(temp_db: None) -> None:
    async def scenario() -> None:
        workflow = await repo.create_workflow(key="wf-stale", name="僵尸链")
        row = await repo.create_workflow_run(
            workflow_id=workflow.id, workflow_name=workflow.name, input_data={}
        )
        assert row.status == "running"

        assert await repo.fail_stale_workflow_runs() == 1
        fresh = await repo.get_workflow_run(row.id)
        assert fresh is not None
        assert fresh.status == "failed"
        assert "重启" in (fresh.error or "")
        assert fresh.finished_at
        # 再次执行无 running 链，返回 0
        assert await repo.fail_stale_workflow_runs() == 0

    asyncio.run(scenario())


def test_orchestrator_retry_reuses_completed_steps(temp_db: None) -> None:
    async def scenario() -> None:
        workflow = await repo.create_workflow(key="wf-retry", name="失败重试")
        await repo.replace_workflow_steps(
            workflow.id,
            [
                {"seq": 0, "agent_id": "http_agent", "input_map": {}},
                {"seq": 1, "agent_id": "web_search", "input_map": {"q": "$.steps.0.output.ok"}},
            ],
        )
        stub = _StubTaskService({0: {"ok": True}, 1: None})
        orchestrator = Orchestrator(stub, poll_interval_s=0.01)  # type: ignore[arg-type]
        started = await orchestrator.run(workflow.id, {})
        failed = await _await_run(orchestrator, started["run_id"])
        assert failed["status"] == "failed"

        # 第二步成功，重试新链时只创建第二步；第一步输出仍可用于映射。
        stub.outputs[1] = {"done": True}
        await repo.update_workflow_run(started["run_id"], api_key_id="key-retry-1")
        retried = await orchestrator.retry(started["run_id"])
        state = await _await_run(orchestrator, retried["run_id"])
        assert state["status"] == "completed"
        assert retried["retry_from_seq"] == 1
        assert [item["step_seq"] for item in stub.created] == [0, 1, 1]
        assert stub.created[-1]["input"] == {"q": True}
        assert stub.created[-1]["api_key_id"] == "key-retry-1"
        retried_row = await repo.get_workflow_run(retried["run_id"])
        assert retried_row is not None and retried_row.api_key_id == "key-retry-1"

    asyncio.run(scenario())


def test_orchestrator_cancel_without_local_task_propagates_to_child(temp_db: None) -> None:
    async def scenario() -> None:
        workflow = await repo.create_workflow(key="wf-cancel-restart", name="重启后取消")
        run = await repo.create_workflow_run(
            workflow_id=workflow.id, workflow_name=workflow.name, input_data={}
        )
        task = await repo.create_task(
            idempotency_key=repo.new_id(),
            task_type="http_agent",
            agent_id="http_agent",
            input_data={},
            status="running",
        )
        child_run = await repo.create_run(
            task_id=task.id,
            agent_id="http_agent",
            agent_version="test",
            model_profile=None,
            input_data={},
            timeout_s=60,
        )
        await repo.update_run(child_run.id, status="running")
        await repo.create_step_run(
            run.id, 0, step_type="agent", agent_id="http_agent",
            task_id=task.id, status="running",
        )

        class CancelStub(_StubTaskService):
            def __init__(self):
                super().__init__({})
                self.cancelled: list[str] = []

            async def cancel(self, task_id: str) -> dict:
                self.cancelled.append(task_id)
                await repo.request_task_cancel(task_id)
                await repo.request_run_cancel(child_run.id)
                await repo.update_task(task_id, status="cancelled", finished_at=repo.utcnow_iso())
                return {"task_id": task_id, "status": "cancelled"}

        stub = CancelStub()
        orchestrator = Orchestrator(stub, poll_interval_s=0.01)  # type: ignore[arg-type]
        result = await orchestrator.cancel(run.id)
        assert result["status"] == "cancelling"
        assert stub.cancelled == [task.id]
        assert (await repo.get_workflow_run(run.id)).cancel_requested is True

        # 子任务已结束后再次取消，可无歧义地结束无主编排链。
        await orchestrator.cancel(run.id)
        assert (await repo.get_workflow_run(run.id)).status == "cancelled"

    asyncio.run(scenario())


def test_orchestrator_diagnose_detects_child_state_mismatch(temp_db: None) -> None:
    async def scenario() -> None:
        workflow = await repo.create_workflow(key="wf-diag", name="诊断")
        run = await repo.create_workflow_run(
            workflow_id=workflow.id, workflow_name=workflow.name, input_data={}
        )
        task = await repo.create_task(
            idempotency_key=repo.new_id(), task_type="http_agent",
            agent_id="http_agent", input_data={}, status="completed",
        )
        await repo.create_step_run(
            run.id, 0, step_type="agent", agent_id="http_agent",
            task_id=task.id, status="running",
        )
        orchestrator = Orchestrator(_StubTaskService({}), poll_interval_s=0.01)  # type: ignore[arg-type]
        diagnosis = await orchestrator.diagnose_run(run.id)
        assert diagnosis is not None and diagnosis["healthy"] is False
        assert diagnosis["issues"][0]["code"] == "step_running_but_task_terminal"
        assert diagnosis["issues"][0]["task_id"] == task.id

    asyncio.run(scenario())


def test_python_step_timeout_kills_child(temp_db: None) -> None:
    async def scenario() -> None:
        from app.services.python_step import PythonStepError, execute_python_step

        started = time.monotonic()
        with pytest.raises(PythonStepError, match="超过|终止"):
            await execute_python_step(
                "while True:\n    pass", {}, timeout_s=0.2
            )
        assert time.monotonic() - started < 3.0
        result = await execute_python_step(
            "result = {'value': input['x']}", {"input": {"x": 7}}
        )
        assert result == {"value": 7}

    asyncio.run(scenario())


def test_model_overrides_persisted_to_run(temp_db: None) -> None:
    async def scenario() -> None:
        task = await repo.create_task(
            idempotency_key="k-override",
            task_type="http_agent",
            agent_id="http_agent",
            input_data={},
            model_overrides={"chat": "cloud-x"},
        )
        assert repo.json_loads(task.model_overrides_json, {}) == {"chat": "cloud-x"}

        run = await repo.create_run(
            task_id=task.id,
            agent_id="http_agent",
            agent_version="0.1.0",
            model_profile="general",
            input_data={},
            timeout_s=600,
            model_overrides={"chat": "cloud-x"},
        )
        assert repo.json_loads(run.model_overrides_json, {}) == {"chat": "cloud-x"}

    asyncio.run(scenario())


# ---- API：workflows CRUD / 队列端点 ----


def test_workflows_api_crud(client: TestClient) -> None:
    headers = auth_headers(client)

    bad = client.post(
        "/api/workflows",
        json={"name": "x", "steps": [{"agent_id": "nope"}]},
        headers=headers,
    )
    assert bad.status_code == 400

    empty = client.post("/api/workflows", json={"name": "x", "steps": []}, headers=headers)
    assert empty.status_code == 400

    created = client.post(
        "/api/workflows",
        json={
            "name": "问答链",
            "steps": [
                {"agent_id": "general_chat", "input_map": {"content": "$.input.q"}},
                {"agent_id": "doc_digest", "condition": {"$.prev.output.ok": True}},
            ],
        },
        headers=headers,
    )
    assert created.status_code == 201
    wf_id = created.json()["id"]

    listed = client.get("/api/workflows", headers=headers)
    assert listed.status_code == 200
    assert any(w["id"] == wf_id and w["step_count"] == 2 for w in listed.json()["items"])

    detail = client.get(f"/api/workflows/{wf_id}", headers=headers)
    assert detail.status_code == 200
    steps = detail.json()["steps"]
    assert steps[0]["input_map"] == {"content": "$.input.q"}
    assert steps[1]["condition"] == {"$.prev.output.ok": True}

    updated = client.put(
        f"/api/workflows/{wf_id}",
        json={"name": "改名", "on_failure": "continue"},
        headers=headers,
    )
    assert updated.status_code == 200
    after = client.get(f"/api/workflows/{wf_id}", headers=headers)
    assert after.json()["name"] == "改名"
    assert after.json()["on_failure"] == "continue"

    runs = client.get(f"/api/workflows/{wf_id}/runs", headers=headers)
    assert runs.status_code == 200
    assert runs.json()["items"] == []

    deleted = client.delete(f"/api/workflows/{wf_id}", headers=headers)
    assert deleted.status_code == 200
    assert client.get(f"/api/workflows/{wf_id}", headers=headers).status_code == 404


def test_workflow_step_params_roundtrip(client: TestClient) -> None:
    headers = auth_headers(client)
    created = client.post(
        "/api/workflows",
        json={
            "name": "参数链",
            "steps": [
                {
                    "agent_id": "http_agent",
                    "params": {"default_timeout_s": 30},
                    "model_overrides": {"chat": "cloud-x"},
                }
            ],
        },
        headers=headers,
    )
    assert created.status_code == 201
    detail = client.get(f"/api/workflows/{created.json()['id']}", headers=headers)
    step = detail.json()["steps"][0]
    assert step["params"] == {"default_timeout_s": 30}
    assert step["model_overrides"] == {"chat": "cloud-x"}

    bad = client.post(
        "/api/workflows",
        json={"name": "非法", "steps": [{"agent_id": "http_agent", "params": [1]}]},
        headers=headers,
    )
    assert bad.status_code == 400


def test_workflow_python_step_roundtrip(client: TestClient) -> None:
    headers = auth_headers(client)

    # python 步骤缺少 code → 400
    bad = client.post(
        "/api/workflows",
        json={"name": "非法", "steps": [{"step_type": "python"}]},
        headers=headers,
    )
    assert bad.status_code == 400

    # step_type 非法 → 400
    bad_type = client.post(
        "/api/workflows",
        json={"name": "非法", "steps": [{"step_type": "shell", "agent_id": "http_agent"}]},
        headers=headers,
    )
    assert bad_type.status_code == 400

    created = client.post(
        "/api/workflows",
        json={
            "name": "Python 链",
            "steps": [
                {"step_type": "python", "code": 'result = {"ok": True}'},
                {"agent_id": "http_agent"},
            ],
        },
        headers=headers,
    )
    assert created.status_code == 201
    detail = client.get(f"/api/workflows/{created.json()['id']}", headers=headers)
    steps = detail.json()["steps"]
    assert steps[0]["step_type"] == "python"
    assert steps[0]["code"] == 'result = {"ok": True}'
    assert steps[0]["agent_id"] == ""
    assert steps[1]["step_type"] == "agent"
    assert steps[1]["code"] is None


def test_task_detail_exposes_output_and_workflow(temp_db: None) -> None:
    """P1：任务详情返回编排来源与 Run 输出，前端才能展示。"""

    async def scenario() -> None:
        from app.domain.agents import create_registry
        from app.domain.runtime.scheduler import Scheduler
        from app.domain.runtime.worker import Worker

        queue = TaskQueue()
        registry = create_registry()
        worker = Worker(queue, registry, None, DbEventEmitter())
        service = TaskService(
            queue=queue, scheduler=Scheduler(queue), registry=registry, worker=worker
        )
        summary, _ = await service.create(
            TaskCreateRequest(agent_id="general_chat", input={"content": "hi"}),
            workflow_id="wf-demo",
            step_seq=2,
        )
        task_id = summary["task_id"]
        run = await repo.create_run(
            task_id=task_id,
            agent_id="general_chat",
            agent_version="0.1.0",
            model_profile="minicpm-think",
            input_data={"content": "hi"},
            timeout_s=600,
        )
        await repo.update_run(run.id, output_json=repo.json_dumps({"text": "ok"}))

        detail = await service.detail(task_id)
        assert detail["workflow_id"] == "wf-demo"
        assert detail["step_seq"] == 2
        assert detail["runs"][0]["output"] == {"text": "ok"}

    asyncio.run(scenario())


def test_agent_config_launch_endpoint_removed(client: TestClient) -> None:
    """Agent 不可直接运行：配置实例的 launch 端点必须已下线。"""
    headers = auth_headers(client)
    created = client.post(
        "/api/agent-configs",
        json={
            "key": "cfg-launch",
            "name": "启动测试",
            "agent_id": "http_agent",
            "tier": "background",
            "params": {},
        },
        headers=headers,
    )
    assert created.status_code in (200, 201), created.text
    config_id = created.json()["id"]

    launched = client.post(
        f"/api/agent-configs/{config_id}/launch", json={}, headers=headers
    )
    assert launched.status_code in (404, 405)


def test_agent_config_update_and_subresource(client: TestClient) -> None:
    """P1：配置可重命名/改 tier；/agents/{id}/configs 子资源可用。"""
    headers = auth_headers(client)
    created = client.post(
        "/api/agent-configs",
        json={
            "key": "cfg-sub",
            "name": "子资源测试",
            "agent_id": "http_agent",
            "tier": "background",
            "params": {},
        },
        headers=headers,
    )
    config_id = created.json()["id"]

    listed = client.get("/api/agents/http_agent/configs", headers=headers)
    assert listed.status_code == 200
    assert any(item["id"] == config_id for item in listed.json()["items"])

    updated = client.put(
        f"/api/agent-configs/{config_id}",
        json={"name": "改名配置", "tier": "interactive"},
        headers=headers,
    )
    assert updated.status_code == 200

    again = client.get("/api/agents/http_agent/configs", headers=headers).json()["items"]
    target = next(item for item in again if item["id"] == config_id)
    assert target["name"] == "改名配置"
    assert target["tier"] == "interactive"

    missing = client.get("/api/agents/nope/configs", headers=headers)
    assert missing.status_code == 404


def test_agent_config_scheduling_fields_merge_into_task(temp_db: None) -> None:
    """P9：通过 config_id 创建的 Task 应合并 AgentConfig 的 tier/priority/timeout_s/model_overrides_json。

    合并规则：显式传入优先级最高，config 作为默认值兜底。
    """
    async def scenario() -> None:
        from app.db import repo as _repo
        from app.domain.agents import create_registry
        from app.domain.runtime import Scheduler, Worker
        from app.domain.runtime.task_queue import TaskQueue
        from app.infra.event_emitter import DbEventEmitter
        from app.services.task import TaskService
        from app.db.models import AgentConfig

        queue = TaskQueue()
        registry = create_registry()
        emitter = DbEventEmitter()
        worker = Worker(queue, registry, None, emitter)
        scheduler = Scheduler(queue)
        svc = TaskService(queue=queue, scheduler=scheduler, registry=registry, worker=worker)

        # 直接在 DB 里插一条 AgentConfig（避免走 API route 多一层转义）
        from app.db.session import get_session_factory
        async with get_session_factory()() as session:
            agent_cfg = AgentConfig(
                id=_repo.new_id(),
                key="cfg-merge",
                name="调度字段合并测试",
                agent_id="http_agent",
                params_json='{"endpoint": "http://example.com"}',
                defaults_json="{}",
                model_overrides_json='{"chat": "cloud-x", "router": "default"}',
                tier="interactive",
                priority=7,
                timeout_s=180,
                dataset_default="{}",
            )
            session.add(agent_cfg)
            await session.commit()
            cfg_id = agent_cfg.id

        # 场景 A：payload 全走默认值，全靠 config 覆盖
        summary, is_new = await svc.create(
            TaskCreateRequest(agent_id="http_agent", input={}, config_id=cfg_id),
        )
        task = await _repo.get_task(summary["task_id"])
        assert is_new
        assert task is not None
        assert task.tier == "interactive"
        assert task.priority == 7
        assert task.timeout_s == 180
        assert _repo.json_loads(task.model_overrides_json, {}) == {"chat": "cloud-x", "router": "default"}
        assert task.agent_config_id == cfg_id

        # 场景 B：显式传入的 timeout_s / model_overrides 应覆盖 config
        # （tier 的显式覆盖有歧义——payload 默认值就是 background，
        #  "显式传 background" 无法与 "用默认值" 区分——这里用 config 相同值）
        summary2, is_new2 = await svc.create(
            TaskCreateRequest(
                agent_id="http_agent",
                input={},
                config_id=cfg_id,
                timeout_s=30,  # 显式指定，覆盖 config 的 180
            ),
            model_overrides={"chat": "local-y"},  # 显式覆盖 config 的 chat
        )
        task2 = await _repo.get_task(summary2["task_id"])
        assert task2 is not None
        assert task2.tier == "interactive"  # payload 走默认 background，config 覆盖
        assert task2.timeout_s == 30       # 显式保留，覆盖 config 的 180
        assert task2.priority == 7          # config 值保留（payload 无此字段）
        # model_overrides：config 为底，显式覆盖 chat，保留 router
        assert _repo.json_loads(task2.model_overrides_json, {}) == {
            "chat": "local-y",
            "router": "default",
        }

        # 场景 C：config.tier=scheduled 但没 scheduled_at → 自动退化为 background
        async with get_session_factory()() as session:
            agent_cfg2 = AgentConfig(
                id=_repo.new_id(),
                key="cfg-sched-no-at",
                name="scheduled 退化测试",
                agent_id="http_agent",
                tier="scheduled",
                timeout_s=600,
                params_json="{}",
                defaults_json="{}",
                model_overrides_json="{}",
                dataset_default="{}",
            )
            session.add(agent_cfg2)
            await session.commit()
            cfg2_id = agent_cfg2.id
        summary3, _ = await svc.create(
            TaskCreateRequest(agent_id="http_agent", input={}, config_id=cfg2_id),
        )
        task3 = await _repo.get_task(summary3["task_id"])
        assert task3 is not None
        assert task3.tier == "background"

    asyncio.run(scenario())


def test_agents_can_instantiate_and_validate_input() -> None:
    """回归：P0-1 SDK 化后 BaseAgent.validate_input 必须具备通用实现。

    否则所有 Agent 都会因抽象方法未实现而无法实例化，任务永久停在 running。
    """
    from app.domain.agents import create_registry
    from app.domain.agents._sdk.base import BaseAgent
    from app.domain.config_errors import ConfigMissingError
    from app.domain.agents._sdk.base import require_config

    assert not getattr(BaseAgent.validate_input, "__isabstractmethod__", False)

    registry = create_registry()
    agent = registry.instantiate("http_agent", None)
    payload = asyncio.run(agent.validate_input({"endpoint": "http://example.com"}))
    assert payload.endpoint == "http://example.com"

    # P8：模型/服务不再内置默认值，缺失时统一抛 ConfigMissingError
    empty = asyncio.run(agent.validate_input({}))
    with pytest.raises(ConfigMissingError):
        require_config(empty, "endpoint", "HTTP 服务地址")
    assert require_config({"model": "qwen"}, "model", "模型") == "qwen"


def test_agent_model_defaults_to_role_anchor() -> None:
    """P8：Agent 配置不填 model 时，使用该 Agent 的默认角色锚点（而非强制报错）。"""
    from types import SimpleNamespace

    from app.domain.agents import create_registry
    from app.infra.model_types import ModelOutput

    captured: list[str] = []

    class _Gateway:
        async def complete(self, target: str, messages, **kwargs) -> ModelOutput:
            captured.append(target)
            return ModelOutput(
                text='{"label": "chat"}',
                prompt_tokens=1,
                completion_tokens=1,
                model=target,
            )

    registry = create_registry()
    agent = registry.instantiate("batch_label", None)
    deps = SimpleNamespace(model_gateway=_Gateway())
    result = asyncio.run(
        agent._handle_item("k", {"text": "你好", "labels": ["chat"]}, deps)
    )

    assert captured == ["fast"]
    assert result["label"] == "chat"


def test_tasks_queue_api_endpoints(client: TestClient) -> None:
    headers = auth_headers(client)

    snapshot = client.get("/api/tasks/queue", headers=headers)
    assert snapshot.status_code == 200
    assert isinstance(snapshot.json()["items"], list)

    missing = client.post("/api/tasks/nope/jump", headers=headers)
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "not_found"

    bad_patch = client.request(
        "PATCH", "/api/tasks/nope", json={"priority": 1}, headers=headers
    )
    assert bad_patch.status_code == 404


# ---- P2：workflow_step_runs 独立持久化 ----


def test_workflow_step_runs_are_persisted(temp_db: None) -> None:
    async def scenario() -> None:
        workflow = await repo.create_workflow(key="wf-step-runs", name="步骤台账")
        await repo.replace_workflow_steps(
            workflow.id,
            [{"seq": 0, "agent_id": "http_agent", "input_map": {}}],
        )
        stub = _StubTaskService({0: {"ok": True}})
        orchestrator = Orchestrator(stub, poll_interval_s=0.01)  # type: ignore[arg-type]
        started = await orchestrator.run(workflow.id, {"target": "x"})
        state = await _await_run(orchestrator, started["run_id"])
        assert state["status"] == "completed"

        rows = await repo.list_step_runs(started["run_id"])
        assert len(rows) == 1
        row = rows[0]
        assert row.seq == 0
        assert row.status == "succeeded"
        assert row.task_id
        assert row.output_json and "ok" in row.output_json
        assert row.started_at and row.finished_at

        run_row = await repo.get_workflow_run(started["run_id"])
        assert run_row is not None
        assert run_row.current_step_seq == 0
        assert run_row.lease_owner is None
    asyncio.run(scenario())


# ---- P10：Schedule 调度支持编排链（workflow_id） ----


def test_schedule_workflow_target_crud_and_fire(temp_db: None) -> None:
    """workflow 计划创建/互斥校验/fire 建链/overlap skip。"""
    async def scenario() -> None:
        from app.domain.agents import create_registry
        from app.domain.runtime.scheduler import Scheduler
        from app.domain.runtime.task_queue import TaskQueue
        from app.domain.runtime.worker import Worker
        from app.infra.event_emitter import DbEventEmitter
        from app.services.orchestrator import Orchestrator
        from app.services.schedule import ScheduleService
        from app.services.task import TaskService

        queue = TaskQueue()
        registry = create_registry()
        worker = Worker(queue, registry, None, DbEventEmitter())
        scheduler = Scheduler(queue)
        await scheduler.start()
        task_service = TaskService(queue=queue, scheduler=scheduler, registry=registry, worker=worker)
        orchestrator = Orchestrator(task_service)
        schedule_service = ScheduleService(task_service, scheduler, orchestrator)

        # 先建一个最小 workflow
        workflow = await repo.create_workflow(key="wf-schedule-test", name="调度测试编排")
        await repo.replace_workflow_steps(
            workflow.id,
            [{"seq": 0, "agent_id": "general_chat", "input_map": {}}],
        )

        # --- 互斥校验 ---
        import pytest

        with pytest.raises(Exception):  # ApiError(validation_error)
            await schedule_service.create({"cron": "* * * * *"})  # 都不传

        with pytest.raises(Exception):
            await schedule_service.create({  # 同时传
                "cron": "* * * * *",
                "agent_id": "general_chat",
                "workflow_id": workflow.id,
            })

        # workflow 不存在
        with pytest.raises(Exception):
            await schedule_service.create({
                "cron": "* * * * *",
                "workflow_id": "nonexistent",
            })

        # --- 创建 workflow 计划 ---
        body = {
            "workflow_id": workflow.id,
            "cron": "*/5 * * * *",
            "timezone": "Asia/Shanghai",
            "overlap_policy": "skip",
            "input": {"query": "hello"},
        }
        result = await schedule_service.create(body)
        assert result["target_type"] == "workflow"
        assert result["workflow_id"] == workflow.id
        assert result["agent_id"] is None
        assert result["enabled"] is True
        assert result["next_run_at"]
        assert result["last_run_id"] is None
        schedule_id = result["id"]

        # --- fire 建链（run_now 绕过时间窗和 overlap） ---
        fired = await schedule_service.fire(schedule_id, force=True)
        assert fired["status"] == "running"
        assert fired["target_type"] == "workflow"
        assert "run_id" in fired
        run_id = fired["run_id"]

        # 验证 DB：WorkflowRun 建出来了
        run_row = await repo.get_workflow_run(run_id)
        assert run_row is not None
        assert run_row.status == "running"
        assert run_row.workflow_id == workflow.id

        # 验证 Schedule 字段更新
        refreshed = await schedule_service.get(schedule_id)
        assert refreshed["last_run_id"] == run_id
        assert refreshed["last_run_type"] == "workflow"
        assert refreshed["last_task_id"] == run_id  # legacy 兼容

        # --- overlap skip：WorkflowRun 仍是 running，再 fire 应跳过 ---
        skipped = await schedule_service.fire(schedule_id, force=False)
        assert skipped["status"] == "skipped_overlap"

        # 但 force=True 仍然可以再建一条链
        fired2 = await schedule_service.fire(schedule_id, force=True)
        assert fired2["status"] == "running"
        run_id2 = fired2["run_id"]
        assert run_id2 != run_id

    asyncio.run(scenario())
