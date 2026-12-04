"""P4 路由评测、badcase、配置版本与实际灰度/回滚测试。"""

from __future__ import annotations

import csv
import io
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.deps import require_user
from app.api.errors import register_exception_handlers
from app.api.routes import router as public_router
from app.api.routes import router_evaluation
from app.infra.router_service import RouterService
from app.runtime_settings import get_runtime_settings
from app.schemas.router import RouteResult
from app.services.route_evaluation import (
    classification_metrics,
    config_diff,
    rollout_bucket,
    select_rollout_mode,
)


class _GatewayMock:
    """RouterService 需要的最小 gateway 接口 mock（含新增 decision 方法）。"""

    async def decision(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        return {
            "intent": "chat",
            "confidence": 0.8,
            "probabilities": {"chat": 0.8, "search": 0.05},
            "fallback": False,
        }

    async def complete(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        return SimpleNamespace(text='{"intent":"chat","confidence":0.9,"probabilities":{}}', prompt_tokens=0, completion_tokens=0, thinking="", usage_estimated=False)


def test_metrics_known_confusion_matrix():
    rows = [
        {"expected": "search", "actual": "search"},
        {"expected": "search", "actual": "chat"},
        {"expected": "chat", "actual": "chat"},
        {"expected": "chat", "actual": "search"},
    ]
    metrics = classification_metrics(rows, [1, 2, 3, 4])
    assert metrics["accuracy"] == 0.5
    assert metrics["misroute_rate"] == 0.5
    assert metrics["search_miss_rate"] == 0.5
    assert metrics["false_search_rate"] == 0.25
    assert 0 <= metrics["macro_f1"] <= 1
    assert metrics["p50_ms"] in {2, 3}
    assert metrics["p95_ms"] == 4


def test_stable_rollout_bucket_and_shadow():
    class Rule:
        mode = "percentage"
        percentage = 50

    first = rollout_bucket("task", "same input")
    assert first == rollout_bucket("task", "same input")
    assert select_rollout_mode(Rule(), "task", "same input") in {"stable", "candidate"}

    Rule.mode = "shadow"
    assert select_rollout_mode(Rule(), "task", "same input") == "shadow"
    Rule.mode = "stable"
    assert select_rollout_mode(Rule(), "task", "same input") == "stable"


def test_config_diff_and_prompt_version_binding_fields():
    diff = config_diff({"router": {"threshold": 0.5, "a": 1}}, {"router": {"threshold": 0.7, "a": 1}})
    assert diff["router.threshold"]["before"] == 0.5
    assert diff["router.threshold"]["after"] == 0.7


class FakeEvaluationRouter:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.labels: dict[str, str] = {}
        self.fail = False

    async def route(self, state: str, **kwargs: Any) -> RouteResult:
        self.calls.append({"state": state, **kwargs})
        if self.fail:
            raise RuntimeError("fake router unavailable")
        intent = self.labels.get(state, "chat")
        return RouteResult(
            intent=intent,
            confidence=0.95,
            probabilities={intent: 0.95},
            fallback=False,
            source="decision",
            model="fake-router",
            elapsed_ms=1,
        )


@pytest.fixture
def evaluation_client(temp_db: None):
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(router_evaluation.router)
    app.include_router(public_router.router)
    app.dependency_overrides[require_user] = lambda: {"username": "alice", "sub": "user-1"}
    fake = FakeEvaluationRouter()
    app.state.router_service = fake
    runtime = get_runtime_settings()
    original = runtime.payload.model_copy(deep=True)
    with TestClient(app) as client:
        yield client, fake
    runtime._payload = original


def _create_set(client: TestClient, *, task: str = "general_chat") -> str:
    response = client.post(
        "/api/router-evaluation/sets",
        json={
            "name": "fixed-regression",
            "task": task,
            "samples": [
                {"input": "today news", "expected_label": "search"},
                {"input": "hello", "expected_label": "chat"},
            ],
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_evaluation_import_run_metrics_and_explicit_badcase(evaluation_client):
    client, router = evaluation_client
    set_id = _create_set(client)

    csv_buffer = io.StringIO()
    writer = csv.DictWriter(csv_buffer, fieldnames=["input", "expected_label", "tags"])
    writer.writeheader()
    writer.writerow({"input": "find docs", "expected_label": "search", "tags": "p4|import"})
    imported = client.post(
        "/api/router-evaluation/sets/import",
        params={"set_id": set_id},
        files={"file": ("fixed.csv", csv_buffer.getvalue().encode(), "text/csv")},
    )
    assert imported.status_code == 201, imported.text
    assert imported.json()["sample_count"] == 3
    assert imported.json()["imported_count"] == 1

    samples = client.get(f"/api/router-evaluation/sets/{set_id}/samples")
    assert samples.status_code == 200
    assert samples.json()["total"] == 3
    assert {item["source"] for item in samples.json()["items"]} == {"manual", "import"}

    router.labels = {"today news": "search", "hello": "chat", "find docs": "chat"}
    run_response = client.post(f"/api/router-evaluation/runs/{set_id}")
    assert run_response.status_code == 200, run_response.text
    run = run_response.json()
    assert run["status"] == "completed"
    assert run["metrics"]["total"] == 3
    assert run["metrics"]["accuracy"] == pytest.approx(2 / 3)
    assert run["metrics"]["sample_count"] == 3
    assert len(run["results"]) == 3
    assert len(router.calls) == 3
    assert all(call["allow_writeback"] is False for call in router.calls)
    assert all(call["task"] == "general_chat" for call in router.calls)

    fetched = client.get(f"/api/router-evaluation/runs/{run['id']}")
    assert fetched.status_code == 200
    assert fetched.json()["status"] == "completed"
    assert fetched.json()["metrics"]["accuracy"] == run["metrics"]["accuracy"]
    metrics = client.get(f"/api/router-evaluation/runs/{run['id']}/metrics")
    assert metrics.status_code == 200
    assert metrics.json()["metrics"]["total"] == 3
    runs = client.get("/api/router-evaluation/runs", params={"set_id": set_id})
    assert runs.status_code == 200
    assert [item["id"] for item in runs.json()["items"]] == [run["id"]]

    # 只有显式从失败结果加入，才创建/进入 badcase 集；原固定集不被污染。
    badcase = client.post(
        "/api/router-evaluation/badcases",
        json={"run_id": run["id"], "correct_label": "search", "reason": "missing-search"},
    )
    assert badcase.status_code == 201, badcase.text
    badcase_body = badcase.json()
    assert badcase_body["source"] == "badcase"
    assert badcase_body["set_id"] != set_id
    assert badcase_body["sample_count"] == 1

    original_samples = client.get(f"/api/router-evaluation/sets/{set_id}/samples").json()["items"]
    assert len(original_samples) == 3
    assert all(item["source"] != "badcase" for item in original_samples)
    badcase_samples = client.get(f"/api/router-evaluation/sets/{badcase_body['set_id']}/samples").json()
    assert badcase_samples["total"] == 1
    assert badcase_samples["items"][0]["input"] == "find docs"
    assert badcase_samples["items"][0]["expected_label"] == "search"
    assert "badcase" in badcase_samples["items"][0]["tags"]

    # 历史 run 保留当时的 3 条结果；新 run 才读取新增样本。
    second_run = client.post(f"/api/router-evaluation/runs/{set_id}").json()
    assert len(second_run["results"]) == 3
    assert len(client.get(f"/api/router-evaluation/runs/{run['id']}").json()["results"]) == 3


def test_json_import_creates_fixed_set(evaluation_client):
    client, _ = evaluation_client
    response = client.post(
        "/api/router-evaluation/sets/import",
        params={"task": "doc_qa", "name": "json-set"},
        files={
            "file": (
                "fixed.json",
                b'{"samples":[{"text":"json input","label":"code","tags":["json"]}]}',
                "application/json",
            )
        },
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["name"] == "json-set"
    assert body["task"] == "doc_qa"
    assert body["sample_count"] == 1
    samples = client.get(f"/api/router-evaluation/sets/{body['id']}/samples").json()["items"]
    assert samples[0]["input"] == "json input"
    assert samples[0]["expected_label"] == "code"
    assert samples[0]["tags"] == ["json"]


def test_badcase_from_route_log_is_explicit_and_does_not_embed(evaluation_client):
    client, _ = evaluation_client
    set_id = _create_set(client)

    class Store:
        async def get_route(self, route_id: str):
            assert route_id == "route-1"
            return {"text": "logged badcase", "task": "doc_qa", "correct_label": "code"}

    client.app.state.vector_layer = SimpleNamespace(store=Store())
    response = client.post(
        "/api/router-evaluation/badcases",
        json={"route_log_id": "route-1", "set_id": set_id, "correct_label": "code"},
    )
    assert response.status_code == 201, response.text
    samples = client.get(f"/api/router-evaluation/sets/{set_id}/samples").json()["items"]
    assert samples[-1]["input"] == "logged badcase"
    assert samples[-1]["source"] == "badcase"


def test_failed_evaluation_is_persisted_and_queryable(evaluation_client):
    client, router = evaluation_client
    set_id = _create_set(client)
    router.fail = True
    response = client.post(f"/api/router-evaluation/runs/{set_id}")
    assert response.status_code == 500

    runs = client.get("/api/router-evaluation/runs", params={"set_id": set_id}).json()["items"]
    assert len(runs) == 1
    run = client.get(f"/api/router-evaluation/runs/{runs[0]['id']}").json()
    assert run["status"] == "failed"
    assert run["finished_at"]
    assert "fake router unavailable" in run["error"]


def test_real_router_evaluation_disables_writeback_and_route_log(evaluation_client, monkeypatch):
    client, _ = evaluation_client
    set_id = _create_set(client)
    _install_model_router(monkeypatch)
    service = RouterService(_GatewayMock(), settings_getter=RouterSettingsStub)
    writebacks: list[tuple[str, str]] = []
    logs: list[dict[str, Any]] = []

    def no_writeback(state, base, generative, task, tenant):
        writebacks.append((state, task))
        return True, "scheduled"

    async def record(entry: dict[str, Any]) -> None:
        logs.append(entry)

    service._schedule_writeback = no_writeback  # type: ignore[method-assign]
    service.vector_layer = SimpleNamespace(record_route=record)
    client.app.state.router_service = service

    response = client.post(f"/api/router-evaluation/runs/{set_id}")
    assert response.status_code == 200, response.text
    assert writebacks == []
    assert logs == []


def test_invalid_candidate_threshold_falls_back_to_stable(monkeypatch):
    calls = _install_model_router(monkeypatch)
    service = RouterService(_GatewayMock(), settings_getter=RouterSettingsStub)

    async def broken_snapshot(rule):
        return {"router": {"fallback_threshold": 999}}

    async def stable_rule(task, state):
        return "candidate", SimpleNamespace(candidate_version=1)

    monkeypatch.setattr(service, "_candidate_snapshot", broken_snapshot)
    monkeypatch.setattr(service, "_rollout_mode", stable_rule)

    async def scenario():
        return await service.route("bad candidate", task="gray-task")

    import asyncio

    result = asyncio.run(scenario())
    assert result.intent == "chat"
    assert result.model == "stable-model"
    assert calls == ["stable-model"]


def test_evaluation_can_run_against_candidate_version(evaluation_client, monkeypatch):
    client, _ = evaluation_client
    set_id = _create_set(client)
    model_calls = _install_model_router(monkeypatch)
    service = RouterService(_GatewayMock(), settings_getter=RouterSettingsStub)
    client.app.state.router_service = service
    candidate = _create_router_version(client, "candidate-model", 0.6)

    response = client.post(
        f"/api/router-evaluation/runs/{set_id}",
        json={"config_version": candidate["version"]},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["metrics"]["config_version"] == candidate["version"]
    assert body["metrics"]["config_snapshot"]["model"]["decision"]["primary"] == "candidate-model"
    assert {item["model"] for item in body["results"]} == {"candidate-model"}
    assert all(model == "candidate-model" for model in model_calls)
    run = client.get(f"/api/router-evaluation/runs/{body['id']}").json()
    assert run["config_version_id"] == candidate["id"]


def test_version_full_snapshot_diff_operator_apply_and_rollback(evaluation_client):
    client, _ = evaluation_client
    base = get_runtime_settings().payload.model_dump(mode="json")

    first = client.post(
        "/api/router-evaluation/versions",
        json={
            "snapshot": {
                "router": {"threshold": 0.7},
                "search": {"max_results": 5},
            },
            "operator": "bob",
            "source": "manual",
        },
    )
    assert first.status_code == 201, first.text
    v1 = first.json()
    assert v1["version"] == 1
    assert v1["operator"] == "bob"
    assert v1["snapshot"]["router"]["fallback_threshold"] == 0.7
    assert v1["snapshot"]["router"]["threshold"] == 0.7
    assert v1["snapshot"]["model"] == base["model"]
    assert v1["snapshot"]["search"]["max_results"] == 5
    assert v1["snapshot"]["search"]["fetch_timeout_s"] == base["search"]["fetch_timeout_s"]
    assert v1["diff"]["router.fallback_threshold"]["before"] == 0.5
    assert v1["diff"]["router.fallback_threshold"]["after"] == 0.7

    second_snapshot = {**base, "router": {**base["router"], "fallback_threshold": 0.9}}
    second = client.post(
        "/api/router-evaluation/versions",
        json={"snapshot": second_snapshot},
    )
    assert second.status_code == 201
    v2 = second.json()
    assert v2["version"] == 2
    assert v2["operator"] == "alice"
    assert v2["diff"]["router.fallback_threshold"]["before"] == 0.7
    assert v2["diff"]["router.fallback_threshold"]["after"] == 0.9

    applied = client.post("/api/router-evaluation/versions/1/apply", json={"operator": "carol"})
    assert applied.status_code == 201, applied.text
    applied_body = applied.json()
    assert applied_body["version"] == 3
    assert applied_body["applied_version"] == 1
    assert applied_body["source"] == "apply:1"
    assert applied_body["operator"] == "carol"
    assert applied_body["current"]["router"]["fallback_threshold"] == 0.7
    assert get_runtime_settings().router.fallback_threshold == 0.7

    rolled_back = client.post(
        "/api/router-evaluation/versions/2/rollback",
        json={"operator": "dave", "stop_rollout": False},
    )
    assert rolled_back.status_code == 201, rolled_back.text
    rollback_body = rolled_back.json()
    assert rollback_body["version"] == 4
    assert rollback_body["rolled_back_to"] == 2
    assert rollback_body["source"] == "rollback:2"
    assert rollback_body["current"]["router"]["fallback_threshold"] == 0.9
    assert get_runtime_settings().router.fallback_threshold == 0.9

    detail = client.get("/api/router-evaluation/versions/1").json()
    assert detail["version"] == 1
    assert detail["snapshot"]["router"]["fallback_threshold"] == 0.7
    versions = client.get("/api/router-evaluation/versions").json()["items"]
    assert [item["version"] for item in versions] == [4, 3, 2, 1]
    assert versions[-1]["snapshot"]["router"]["fallback_threshold"] == 0.7
    assert versions[-2]["snapshot"]["router"]["fallback_threshold"] == 0.9


class RouterSettingsStub:
    def __init__(self) -> None:
        from app.schemas.settings import RouterSettings

        self.router = RouterSettings(fallback_enabled=False, fallback_threshold=0.9)
        self.model = SimpleNamespace(
            decision=SimpleNamespace(primary="stable-model"),
            reasoning=SimpleNamespace(primary=""),
        )


def _install_model_router(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Monkeypatch _GatewayMock.decision to return intent based on model key."""
    calls: list[str] = []

    async def fake_decision(self, target, state, **kw):
        calls.append(target)
        intent = "search" if target == "candidate-model" else "chat"
        return {
            "intent": intent,
            "confidence": 0.99,
            "probabilities": {intent: 0.99},
            "fallback": False,
        }

    monkeypatch.setattr(_GatewayMock, "decision", fake_decision)
    return calls


def _create_router_version(client: TestClient, decision_model: str, threshold: float) -> dict:
    response = client.post(
        "/api/router-evaluation/versions",
        json={
            "snapshot": {
                "model": {"decision": {"primary": decision_model}},
                "router": {"fallback_enabled": False, "fallback_threshold": threshold},
            }
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_shadow_stable_ratio_task_isolation_and_rollback_restores_stable(
    evaluation_client, monkeypatch: pytest.MonkeyPatch
):
    client, _ = evaluation_client
    model_calls = _install_model_router(monkeypatch)
    service = RouterService(_GatewayMock(), settings_getter=RouterSettingsStub)
    client.app.state.router_service = service

    stable = _create_router_version(client, "stable-model", 0.8)
    candidate = _create_router_version(client, "candidate-model", 0.6)

    shadow = client.post(
        "/api/router-evaluation/rollout",
        json={"task": "gray-task", "mode": "shadow", "candidate_version": candidate["version"]},
    )
    assert shadow.status_code == 200, shadow.text
    shadow_result = client.post(
        "/api/router/route",
        json={"state": "shadow input", "task": "gray-task"},
    )
    assert shadow_result.status_code == 200, shadow_result.text
    assert shadow_result.json()["intent"] == "chat"
    assert shadow_result.json()["model"] == "stable-model"
    shadow_logs = client.get("/api/router-evaluation/shadow-logs", params={"task": "gray-task"})
    assert shadow_logs.status_code == 200
    item = shadow_logs.json()["items"][0]
    assert item["stable_result"]["intent"] == "chat"
    assert item["candidate_result"]["intent"] == "search"
    assert item["candidate_version"] == candidate["version"]

    in_bucket_input = next(
        f"ratio-in-{index}" for index in range(1000)
        if rollout_bucket("gray-task", f"ratio-in-{index}") < 50
    )
    out_bucket_input = next(
        f"ratio-out-{index}" for index in range(1000)
        if rollout_bucket("gray-task", f"ratio-out-{index}") >= 50
    )
    percentage = client.post(
        "/api/router-evaluation/rollout",
        json={
            "task": "gray-task",
            "mode": "percentage",
            "candidate_version": candidate["version"],
            "percentage": 50,
        },
    )
    assert percentage.status_code == 200

    def route_sync(text: str, task: str) -> RouteResult:
        async def invoke() -> RouteResult:
            return await service.route(text, task=task)

        return client.portal.call(invoke)

    first_candidate = route_sync(in_bucket_input, "gray-task")
    second_candidate = route_sync(in_bucket_input, "gray-task")
    assert first_candidate.intent == "search"
    assert second_candidate.intent == "search"
    assert first_candidate.model == "candidate-model"
    assert route_sync(out_bucket_input, "gray-task").intent == "chat"
    # 其他 task 不受 gray-task 规则影响。
    assert route_sync(in_bucket_input, "other-task").intent == "chat"

    before_rollback = len(model_calls)
    rollback = client.post(
        f"/api/router-evaluation/versions/{stable['version']}/rollback",
        json={"operator": "ops", "task": "gray-task"},
    )
    assert rollback.status_code == 201, rollback.text
    assert rollback.json()["rolled_back_to"] == stable["version"]
    assert rollback.json()["rollout_rules_reset"] == 1
    rule = client.get("/api/router-evaluation/rollout", params={"task": "gray-task"}).json()
    assert rule["mode"] == "stable"
    assert rule["percentage"] == 0
    assert rule["candidate_version"] is None

    recovered = route_sync(in_bucket_input, "gray-task")
    assert recovered.intent == "chat"
    assert recovered.model == "stable-model"
    assert len(model_calls) == before_rollback + 1

    versions = client.get("/api/router-evaluation/versions").json()["items"]
    assert versions[0]["version"] == 3
    assert versions[0]["source"] == f"rollback:{stable['version']}"
    assert versions[0]["operator"] == "ops"
    assert versions[1]["snapshot"]["model"]["decision"]["primary"] == "candidate-model"


# ---- A8：并发创建版本（唯一约束 + 重试）----


def test_concurrent_version_creation_yields_unique_gapless_numbers(temp_db):
    """5 个并发请求同时创建版本，验证最终版本号唯一、连续、共 5 条。"""
    import asyncio

    from app.api.routes.router_evaluation import _append_version
    from app.db.models import RouterConfigVersion
    from app.db.session import get_session_factory
    from app.runtime_settings import get_runtime_settings
    from sqlalchemy import select, func

    N = 5
    base = get_runtime_settings().payload.model_dump(mode="json")

    async def _concurrent():
        tasks = [
            _append_version(base, operator=f"worker-{i}", source="concurrent")
            for i in range(N)
        ]
        return await asyncio.gather(*tasks)

    results = asyncio.run(_concurrent())

    # 版本号必须唯一
    versions = sorted(r.version for r in results)
    assert len(set(versions)) == N, f"有重复版本号: {versions}"
    # 版本号必须从 1 连续到 N，无间隙
    assert versions == list(range(1, N + 1)), f"版本号有间隙: {versions}"

    # 数据库里确实落了 N 行
    async def _count():
        async with get_session_factory()() as session:
            row = (await session.execute(select(func.count()).select_from(RouterConfigVersion))).scalar_one()
        return row

    assert asyncio.run(_count()) == N


def test_concurrent_versions_then_sequential_continue_from_max(temp_db):
    """并发 3 个 → 再串行 2 个，验证版本号不冲突、不回退。"""
    import asyncio

    from app.api.routes.router_evaluation import _append_version
    from app.runtime_settings import get_runtime_settings

    base = get_runtime_settings().payload.model_dump(mode="json")

    async def _do():
        # 并发 3 个
        a, b, c = await asyncio.gather(*[
            _append_version(base, operator=f"w-{i}", source="mix") for i in range(3)
        ])
        # 串行 2 个
        d = await _append_version(base, operator="s-1", source="seq")
        e = await _append_version(base, operator="s-2", source="seq")
        return sorted([a.version, b.version, c.version, d.version, e.version])

    versions = asyncio.run(_do())
    assert versions == [1, 2, 3, 4, 5]
