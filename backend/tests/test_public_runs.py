"""P3 公共 Agent Runs：幂等、归属、状态与取消。"""

from __future__ import annotations

import asyncio
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api.security import hash_password
from app.config import get_config
from app.db import repo
from app.main import app


@pytest.fixture
def client(temp_db, monkeypatch):
    cfg = get_config()
    monkeypatch.setattr(cfg, "api_key_pepper", "test-pepper-at-least-16-bytes")
    monkeypatch.setattr(cfg, "jwt_secret", "unit-test-secret")
    original = cfg.admin_password_hash
    cfg.admin_password_hash = hash_password("secret")
    with TestClient(app) as test_client:
        yield test_client
    cfg.admin_password_hash = original


def _admin(client):
    token = client.post("/api/auth/login", json={"username": "admin", "password": "secret"}).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _key(client, **extra):
    body = {
        "name": "runs",
        "scopes": ["agents:run", "workflows:run", "runs:read"],
        "allowed_agents": ["general_chat"],
    }
    body.update(extra)
    response = client.post("/api/api-keys", json=body, headers=_admin(client))
    assert response.status_code == 201, response.text
    return {"Authorization": f"Bearer {response.json()['api_key']}"}


def test_agent_run_idempotency_ownership_and_cancel(client, monkeypatch):
    headers = _key(client)
    other = _key(client, name="other", allowed_agents=[])

    # 固定为 queued 场景，避免真实 Worker 在取消前因缺少模型而快速失败，
    # 使 API 测试退化成不确定的“终态 409”。
    async def _no_enqueue(*args, **kwargs):
        return True

    monkeypatch.setattr(client.app.state.task_service.queue, "enqueue", _no_enqueue)
    payload = {"input": {"content": "hello"}}

    first = client.post("/v1/agents/general_chat/runs", headers={**headers, "Idempotency-Key": "same"}, json=payload)
    assert first.status_code == 202, first.text
    run_id = first.json()["id"]
    assert first.json()["object"] == "agent.run"
    assert first.json()["status"] in {"queued", "running"}

    replay = client.post("/v1/agents/general_chat/runs", headers={**headers, "Idempotency-Key": "same"}, json=payload)
    assert replay.status_code == 200 and replay.json()["id"] == run_id
    conflict = client.post(
        "/v1/agents/general_chat/runs", headers={**headers, "Idempotency-Key": "same"},
        json={"input": {"content": "different"}},
    )
    assert conflict.status_code == 409

    assert client.get(f"/v1/runs/{run_id}", headers=headers).status_code == 200
    hidden = client.get(f"/v1/runs/{run_id}", headers=other)
    assert hidden.status_code == 404

    cancelled = client.post(f"/v1/runs/{run_id}/cancel", headers=headers)
    assert cancelled.status_code == 200
    # running Task 的取消是异步协作过程：接口可先返回 running/cancelling，
    # 但 cancel_requested 必须立即持久化；queued 则直接 cancelled。
    assert cancelled.json()["status"] in {"cancelled", "queued", "running"}
    assert cancelled.json().get("cancel_requested") is True
    final = client.get(f"/v1/runs/{run_id}", headers=headers)
    assert final.status_code == 200
    # 事件端点执行归属与 agent 白名单检查；不存在的 run 不泄露。
    assert client.get(f"/v1/runs/{run_id}/events?after_seq=0", headers=other).status_code == 404


def test_public_run_model_field_whitelist(client):
    headers = _key(client, allowed_models=["allowed-model"])
    denied = client.post(
        "/v1/agents/general_chat/runs", headers=headers,
        json={"input": {"content": "hi", "model": "other-model"}},
    )
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "api_key_model_forbidden"

    # 批处理条目内的业务字段名 model 不应被误认为顶层模型选择器。
    accepted = client.post(
        "/v1/agents/general_chat/runs", headers=headers,
        json={"input": {"content": "hi", "items": [{"model": "business-data"}]}},
    )
    assert accepted.status_code in {202, 400, 422}


def test_task_usage_filters_to_selected_run(temp_db):
    """同一 Task 的历史 Run token 不得计入当前 Run。"""
    from app.infra.gateway.context import CallRecord
    from app.services.run_usage import task_usage

    def record(call_id: str, task_id: str, run_id: str, prompt: int, completion: int) -> CallRecord:
        return CallRecord(
            call_id=call_id, ts_queued="2026-12-03T00:00:00Z", ts_started=None,
            ts_finished=None, source="agent", priority=3, request_id=None,
            message_id=None, task_id=task_id, run_id=run_id, agent_id="general_chat",
            target="general", registry_key="m", provider_key="p", model_id="m",
            op="chat", status="ok", attempt=1, error_type=None, http_status=None,
            queue_wait_ms=0, ttft_ms=None, duration_ms=1, prompt_tokens=prompt,
            completion_tokens=completion, tokens_per_sec=None, batch_size=None,
            prompt_preview="", output_preview="", options_json="{}",
        )

    async def scenario():
        task = await repo.create_task(
            idempotency_key="usage-task", task_type="general_chat",
            agent_id="general_chat", input_data={"content": "hi"},
        )
        first = await repo.create_run(
            task_id=task.id, agent_id="general_chat", agent_version="1",
            model_profile=None, input_data={}, timeout_s=60,
        )
        second = await repo.create_run(
            task_id=task.id, agent_id="general_chat", agent_version="1",
            model_profile=None, input_data={}, timeout_s=60,
        )
        await repo.insert_model_call_log(record("usage-old", task.id, first.id, 100, 50))
        await repo.insert_model_call_log(record("usage-new", task.id, second.id, 7, 3))

        current = await task_usage(task.id, second.id)
        all_runs = await task_usage(task.id)
        assert current == {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10}
        assert all_runs["total_tokens"] == 160

    asyncio.run(scenario())


def test_agent_run_input_and_authorization(client):
    headers = _key(client)
    forbidden = client.post("/v1/agents/unknown/runs", headers=headers, json={"input": {}})
    assert forbidden.status_code == 403
    other_agent = client.post(
        "/v1/agents/http_agent/runs", headers=headers, json={"input": {"url": "http://x"}}
    )
    assert other_agent.status_code == 403

    unrestricted = _key(client, name="all", allowed_agents=[])
    invalid = client.post("/v1/agents/general_chat/runs", headers=unrestricted, json={"input": {"unknown": 1}})
    assert invalid.status_code in {400, 422}


def test_agent_run_concurrent_idempotency_single_task(temp_db, monkeypatch):
    """多个独立请求同时插入同一幂等键时，唯一约束只允许一个 Task。"""
    cfg = get_config()
    monkeypatch.setattr(cfg, "api_key_pepper", "test-pepper-at-least-16-bytes")
    monkeypatch.setattr(cfg, "jwt_secret", "unit-test-secret")
    original_hash = cfg.admin_password_hash
    cfg.admin_password_hash = hash_password("secret")
    try:
        with TestClient(app) as client:
            headers = _key(client)
            payload = {"input": {"content": "concurrent"}, "timeout_s": 30}

            def submit(_index: int):
                return client.post(
                    "/v1/agents/general_chat/runs",
                    headers={**headers, "Idempotency-Key": "race"},
                    json=payload,
                )

            with ThreadPoolExecutor(max_workers=4) as pool:
                responses = list(pool.map(submit, range(4)))
            assert all(r.status_code in {200, 202} for r in responses), [r.text for r in responses]
            run_ids = {response.json()["id"] for response in responses}
            assert len(run_ids) == 1
            assert sum(response.status_code == 202 for response in responses) == 1

        db_path = Path(cfg.database_url.removeprefix("sqlite:///"))
        with sqlite3.connect(db_path) as connection:
            count = connection.execute(
                "SELECT count(*) FROM tasks WHERE idempotency_key LIKE '%:race'"
            ).fetchone()[0]
        assert count == 1
    finally:
        cfg.admin_password_hash = original_hash


def test_public_run_events_after_seq_and_last_event_id(client):
    headers = _key(client)

    async def seed():
        task = await repo.create_task(
            idempotency_key="events-task",
            task_type="general_chat",
            agent_id="general_chat",
            input_data={"content": "hi"},
            status="running",
            api_key_id=None,
        )
        # 将任务归属到当前 Key；Key ID 从管理列表获取，避免依赖内部上下文。
        keys = await repo.list_api_keys()
        key = next(item for item in keys if item.name == "runs")
        await repo.update_task(task.id, api_key_id=key.id)
        run = await repo.create_run(
            task_id=task.id,
            agent_id="general_chat",
            agent_version="1",
            model_profile=None,
            input_data={},
            timeout_s=30,
        )
        await repo.update_task(task.id, status="completed", finished_at=repo.utcnow_iso())
        emitter = client.app.state.event_emitter
        await emitter.emit("run", run.id, "run_started", {"run_id": run.id})
        await emitter.emit(
            "run", run.id, "step_progress", {"run_id": run.id, "message": "half"}
        )
        await emitter.emit(
            "run", run.id, "run_completed",
            {"run_id": run.id, "result": {"text": "done"}, "status": "succeeded"},
        )
        return task.id, run.id

    task_id, _run_id = asyncio.run(seed())
    with client.stream(
        "GET", f"/v1/runs/{task_id}/events?after_seq=0", headers=headers
    ) as response:
        assert response.status_code == 200
        body = "".join(response.iter_lines())
    assert "event: run.started" in body
    assert "event: step_progress" in body
    assert "event: run.completed" in body
    assert body.count("id: 1") >= 1
    assert body.count("id: 2") >= 1
    assert body.count("id: 3") >= 1

    with client.stream(
        "GET", f"/v1/runs/{task_id}/events?after_seq=1", headers=headers
    ) as response:
        assert response.status_code == 200
        replay = "".join(response.iter_lines())
    assert "run.started" not in replay
    assert "step_progress" in replay and "run.completed" in replay

    with client.stream(
        "GET", f"/v1/runs/{task_id}/events",
        headers={**headers, "Last-Event-ID": "2"},
    ) as response:
        assert response.status_code == 200
        header_replay = "".join(response.iter_lines())
    assert "step_progress" not in header_replay
    assert "run.completed" in header_replay


def test_workflow_run_idempotency_and_ownership(client):
    headers = _key(client, allowed_workflows=[])

    async def seed():
        workflow = await repo.create_workflow(key="public-wf", name="公共链")
        await repo.replace_workflow_steps(workflow.id, [{"seq": 0, "agent_id": "general_chat"}])
        return workflow.id

    workflow_id = asyncio.run(seed())
    body = {"input": {"content": "hello"}}
    first = client.post(
        f"/v1/workflows/{workflow_id}/runs",
        headers={**headers, "Idempotency-Key": "wf-same"}, json=body,
    )
    assert first.status_code == 202, first.text
    run_id = first.json()["id"]
    replay = client.post(
        f"/v1/workflows/{workflow_id}/runs",
        headers={**headers, "Idempotency-Key": "wf-same"}, json=body,
    )
    assert replay.status_code == 200 and replay.json()["id"] == run_id
    detail = client.get(f"/v1/workflow-runs/{run_id}", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["object"] == "workflow.run"

    other = _key(client, name="wf-other", allowed_workflows=[])
    assert client.get(f"/v1/workflow-runs/{run_id}", headers=other).status_code == 404
