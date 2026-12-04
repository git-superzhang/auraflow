"""Task13：可复现的 API/状态契约与冒烟准入检查。

不依赖真实 Ollama、SearXNG、云端 Provider；数据库相关用例使用 temp_db。
"""

from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
from types import SimpleNamespace

from app.api.routes.public_runs import _PUBLIC_TASK_STATUS, _run_resource, _workflow_resource
from app.db import repo
from app.services.orchestrator import serialize_run
from app.services.task import TERMINAL_STATUSES

ROOT = Path(__file__).resolve().parents[2]


def _load(relative: str, name: str):
    path = ROOT / relative
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


contracts = _load("scripts/check_api_contracts.py", "check_api_contracts_task13")
smoke = _load("tests/smoke/api_smoke.py", "api_smoke_task13")


TASK_STATES = {"queued", "scheduled", "running", "completed", "failed", "cancelled"}
RUN_ACTIVE_STATES = {"created", "running", "retrying", "waiting_io"}
RUN_TERMINAL_STATES = {"succeeded", "failed", "cancelled"}
WORKFLOW_STATES = {"running", "completed", "failed", "cancelled"}
STEP_STATES = {"pending", "running", "succeeded", "failed", "cancelled", "skipped"}


def test_route_authentication_openapi_and_docs_contract() -> None:
    errors, summary = contracts.check_contracts()
    assert errors == []
    assert summary["openapi_operations"] == summary["operations"]
    inventory = {(row["method"], row["path"], row["auth"]) for row in summary["inventory"]}
    assert ("GET", "/healthz", "public") in inventory
    assert ("POST", "/api/auth/login", "public") in inventory
    assert ("GET", "/api/tasks", "user") in inventory
    assert ("POST", "/api/workflows/{workflow_id}/run", "user") in inventory
    assert ("GET", "/v1/models", "api_key") in inventory
    assert ("POST", "/v1/agents/{agent_id}/runs", "api_key") in inventory
    assert ("POST", "/v1/workflows/{workflow_id}/runs", "api_key") in inventory


def test_new_anonymous_management_route_fails_scan() -> None:
    rows = [
        {"method": "GET", "path": "/api/new-anonymous", "auth": "public"},
        {"method": "POST", "path": "/v1/new-public", "auth": "user"},
        {"method": "GET", "path": "/healthz", "auth": "public"},
        {"method": "GET", "path": "/api/ok", "auth": "user"},
        {"method": "GET", "path": "/v1/ok", "auth": "api_key"},
    ]
    errors = contracts.authentication_errors(rows)
    assert any("/api/new-anonymous" in error and "require_user" in error for error in errors)
    assert any("/v1/new-public" in error and "require_api_key" in error for error in errors)
    assert len(errors) == 2


def test_smoke_preflight_requires_target_credentials_and_explicit_approval() -> None:
    assert {
        "AURAFLOW_SMOKE_BASE_URL 必填",
        "AURAFLOW_SMOKE_USERNAME 必填",
        "AURAFLOW_SMOKE_PASSWORD 必填",
        "必须设置 AURAFLOW_SMOKE_ALLOWED=1，明确允许对测试环境写入数据",
    } <= set(smoke.preflight({}))

    env = {
        "AURAFLOW_SMOKE_BASE_URL": "http://127.0.0.1:8000",
        "AURAFLOW_SMOKE_USERNAME": "test-admin",
        "AURAFLOW_SMOKE_PASSWORD": "not-a-real-password",
    }
    assert len(smoke.preflight(env)) == 1
    assert smoke.preflight({**env, "AURAFLOW_SMOKE_ALLOWED": "1"}) == []
    assert smoke.preflight({**env, "AURAFLOW_SMOKE_ALLOWED": "yes"})
    assert smoke.preflight({**env, "AURAFLOW_SMOKE_ALLOWED": "1", "AURAFLOW_SMOKE_BASE_URL": "not-a-url"})

    source = (ROOT / "tests" / "smoke" / "api_smoke.py").read_text(encoding="utf-8")
    assert "admin123" not in source
    assert 'json={"username": USERNAME, "password": PASSWORD}' in source


def test_task_and_run_state_vocabularies_and_public_mapping() -> None:
    assert TERMINAL_STATUSES == {"completed", "failed", "cancelled"}
    assert _PUBLIC_TASK_STATUS == {
        "queued": "queued",
        "scheduled": "queued",
        "running": "running",
        "completed": "succeeded",
        "failed": "failed",
        "cancelled": "cancelled",
    }
    assert set(_PUBLIC_TASK_STATUS) == TASK_STATES
    assert set(_PUBLIC_TASK_STATUS.values()) == {
        "queued", "running", "succeeded", "failed", "cancelled"
    }
    # 内部 completed 与 Run/Step 的 succeeded 不得混用。
    assert "succeeded" not in TASK_STATES
    assert "completed" not in RUN_ACTIVE_STATES | RUN_TERMINAL_STATES
    assert "completed" in WORKFLOW_STATES
    assert "succeeded" in STEP_STATES


def test_illegal_terminal_task_transitions_are_rejected(temp_db) -> None:
    async def scenario() -> None:
        task = await repo.create_task(
            idempotency_key="contract-task",
            task_type="agent",
            agent_id="general_chat",
            input_data={},
        )
        assert task.status == "queued"
        assert await repo.claim_task(task.id, "worker-a", 120)
        run = await repo.create_run(
            task_id=task.id,
            agent_id="general_chat",
            agent_version="1",
            model_profile=None,
            input_data={},
            timeout_s=60,
            lease_owner="worker-a",
            lease_expires_at=repo.utc_after(120),
        )
        assert await repo.finish_task_and_run(
            task.id, run.id, "worker-a", "completed", output_json='{"ok": true}'
        )
        final_task = await repo.get_task(task.id)
        final_run = await repo.get_run(run.id)
        assert final_task is not None and final_task.status == "completed"
        assert final_run is not None and final_run.status == "succeeded"
        assert final_task.finished_at and final_run.finished_at

        # 终态不能重新领取、取消、重试或被晚到的执行者改成 failed。
        assert not await repo.claim_task(task.id, "worker-b", 120)
        assert not await repo.request_task_cancel(task.id)
        assert not await repo.schedule_retry_task(task.id, "worker-a", 0, "late")
        assert not await repo.finish_task_and_run(task.id, run.id, "worker-a", "failed")
        unchanged = await repo.get_task(task.id)
        unchanged_run = await repo.get_run(run.id)
        assert unchanged is not None and unchanged.status == "completed"
        assert unchanged_run is not None and unchanged_run.status == "succeeded"
        public_run = await _run_resource(unchanged, "rid")
        assert public_run["status"] == "succeeded"
        assert public_run["output"] == {"ok": True}
        assert public_run["request_id"] == "rid"

    asyncio.run(scenario())


def test_cancel_queued_requires_intent_and_is_terminal(temp_db) -> None:
    async def scenario() -> None:
        task = await repo.create_task(
            idempotency_key="contract-cancel",
            task_type="agent",
            agent_id="general_chat",
            input_data={},
        )
        assert not await repo.cancel_queued_task(task.id)
        assert (await repo.get_task(task.id)).status == "queued"
        assert await repo.request_task_cancel(task.id)
        cancelled = await repo.get_task(task.id)
        assert cancelled is not None and cancelled.status == "cancelled"
        assert not await repo.activate_scheduled_task(task.id)
        assert not await repo.cancel_queued_task(task.id)

    asyncio.run(scenario())


def test_workflow_and_step_state_contract(temp_db) -> None:
    async def scenario() -> None:
        row = await repo.create_workflow_run(
            workflow_id="wf-contract",
            workflow_name="contract",
            input_data={},
        )
        assert row.status == "running"
        assert await repo.claim_workflow_run(row.id, "orch-a", 120)
        step = await repo.create_step_run(
            row.id, 0, step_type="python", agent_id="", task_id=None, status="running"
        )
        assert step.status == "running" and step.attempt == 1
        assert await repo.update_step_run(
            row.id, 0, status="succeeded", output_json='{"ok": true}',
            finished_at=repo.utcnow_iso(),
        )
        assert await repo.finish_workflow_run(row.id, "orch-a", "completed")
        final = await repo.get_workflow_run(row.id)
        assert final is not None and final.status == "completed"
        assert not await repo.heartbeat_workflow_run(row.id, "orch-a", 120)
        assert not await repo.finish_workflow_run(row.id, "orch-a", "failed")

        serialized = serialize_run(final)
        assert serialized["status"] == "completed"
        assert isinstance(serialized["started_at"], float)
        assert isinstance(serialized["finished_at"], float)
        steps = await repo.list_step_runs(row.id)
        assert len(steps) == 1 and steps[0].status == "succeeded"

        # 失败步重试会复用同一 (run, seq)，增加 attempt，而不是产生重复步骤。
        retry_row = await repo.create_workflow_run(
            workflow_id="wf-contract", workflow_name="contract", input_data={}
        )
        await repo.create_step_run(
            retry_row.id, 0, step_type="agent", agent_id="general_chat",
            task_id="task-1", status="running",
        )
        await repo.update_step_run(retry_row.id, 0, status="failed")
        retried = await repo.create_step_run(
            retry_row.id, 0, step_type="agent", agent_id="general_chat",
            task_id="task-2", status="running",
        )
        assert retried.attempt == 2 and retried.task_id == "task-2"
        assert len(await repo.list_step_runs(retry_row.id)) == 1

        # 公共 Workflow 映射只把 completed 改为 succeeded，不暴露内部 finished 状态。
        resource = await _workflow_resource(final, "rid")
        assert resource["object"] == "workflow.run"
        assert resource["status"] == "succeeded"
        assert resource["request_id"] == "rid"
        assert set(resource["usage"]) == {"prompt_tokens", "completion_tokens", "total_tokens"}
        for status, expected in (
            ("running", "running"), ("failed", "failed"), ("cancelled", "cancelled")
        ):
            probe = SimpleNamespace(
                id=row.id, workflow_id="wf", status=status, error=None,
                current_step_seq=0, started_at=None, finished_at=None,
                cancel_requested=False,
            )
            assert (await _workflow_resource(probe, "rid"))["status"] == expected

    asyncio.run(scenario())


def test_public_run_resource_mapping_for_every_task_state(temp_db) -> None:
    from app.api.routes.public_runs import _run_resource

    async def scenario() -> None:
        for index, status in enumerate(sorted(TASK_STATES)):
            task = await repo.create_task(
                idempotency_key=f"public-{index}",
                task_type="agent",
                agent_id="general_chat",
                input_data={},
                status=status,
            )
            run = await repo.create_run(
                task_id=task.id,
                agent_id="general_chat",
                agent_version="1",
                model_profile=None,
                input_data={},
                timeout_s=60,
            )
            if status == "completed":
                await repo.update_run(run.id, output_json='{"answer": 42}')
            refreshed = await repo.get_task(task.id)
            assert refreshed is not None
            body = await _run_resource(refreshed, "request-id")
            assert body["object"] == "agent.run"
            assert body["status"] == _PUBLIC_TASK_STATUS[status]
            assert set(body["usage"]) == {"prompt_tokens", "completion_tokens", "total_tokens"}
            assert body["request_id"] == "request-id"
            assert body["cancel_requested"] is False
            if status == "completed":
                assert body["output"] == {"answer": 42}
            else:
                assert body["output"] is None

    asyncio.run(scenario())


def test_ci_uses_reproducible_python_and_node_commands() -> None:
    text = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "python -m pytest" in text
    assert "requirements-dev.txt" in text
    assert "python -m compileall" in text
    assert "python ../scripts/check_api_contracts.py" in text
    assert "npm ci" in text
    assert "npm run typecheck" in text and "npm run build" in text
    assert "node-version: '22'" in text
    assert "/home/superz/.local/bin/pytest" not in text
