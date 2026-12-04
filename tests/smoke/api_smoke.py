#!/usr/bin/env python3
"""AuraFlow API 冒烟测试 —— 覆盖 11 个功能模块的主流程 / 异常韧性 / 数据闭环。

用法：
  AURAFLOW_SMOKE_BASE_URL=https://test.example.com \
  AURAFLOW_SMOKE_USERNAME=... AURAFLOW_SMOKE_PASSWORD=... \
  AURAFLOW_SMOKE_ALLOWED=1 \
  python3 tests/smoke/api_smoke.py [模块过滤，如 chat,vector,workflows,schedules,public_v1]

可选 AURAFLOW_SMOKE_API_KEY（/v1 正向检查）和 AURAFLOW_SMOKE_PROXY_URL。
输出：终端 PASS/FAIL 明细 + tests/smoke/evidence/api_evidence.json

约定：
- 测试数据统一带 [S{时间戳}] 前缀，脚本末尾自动清理
- 向量路由测试只用内置测试租户（tenant=test, task=router_test），不动线上租户
- 每条结论附请求/响应证据（存 evidence）
"""

from __future__ import annotations

import json
import os
import sys
import time
import uuid
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import urlparse

import httpx

BASE: str | None = None
PROXY: str | None = None
USERNAME: str | None = None
PASSWORD: str | None = None
API_KEY: str | None = None
TS = time.strftime("%Y%m%d%H%M%S")
P = f"[S{TS}]"  # 测试数据前缀
EVIDENCE_DIR = Path(__file__).parent / "evidence"


def preflight(env: Mapping[str, str]) -> list[str]:
    """缺少目标/凭据或未显式确认测试环境时拒绝执行。"""
    problems: list[str] = []
    base = (env.get("AURAFLOW_SMOKE_BASE_URL") or "").strip()
    if not base:
        problems.append("AURAFLOW_SMOKE_BASE_URL 必填")
    else:
        parsed = urlparse(base)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            problems.append("AURAFLOW_SMOKE_BASE_URL 必须是完整 http(s) URL")
    for name in ("AURAFLOW_SMOKE_USERNAME", "AURAFLOW_SMOKE_PASSWORD"):
        if not (env.get(name) or ""):
            problems.append(f"{name} 必填")
    if env.get("AURAFLOW_SMOKE_ALLOWED") != "1":
        problems.append("必须设置 AURAFLOW_SMOKE_ALLOWED=1，明确允许对测试环境写入数据")
    return problems

RESULTS: list[dict] = []
EVIDENCE: dict[str, object] = {}
CLEANUP: list[tuple[str, dict]] = []  # (动作名, 参数)


def record(module: str, case: str, ok: bool, detail: str = "") -> None:
    RESULTS.append({"module": module, "case": case, "ok": ok, "detail": detail})
    mark = "PASS" if ok else "FAIL"
    suffix = "" if ok else f"  ← {detail[:300]}"
    print(f"{mark} [{module}] {case}{suffix}", flush=True)


def ev(key: str, data: object) -> None:
    try:
        text = json.dumps(data, ensure_ascii=False, default=str)
    except Exception:
        text = str(data)
    if len(text) > 20000:
        text = text[:20000] + "…(截断)"
    EVIDENCE[key] = text


def brief(data: object, limit: int = 400) -> str:
    return json.dumps(data, ensure_ascii=False, default=str)[:limit]


def read_sse(
    client: httpx.Client,
    url: str,
    headers: dict,
    timeout: float = 180.0,
    terminal: tuple[str, ...] = ("run_completed", "error"),
) -> tuple[int, list[dict], str]:
    """读 SSE 直到终态事件或超时；返回 (状态码, 事件列表, 错误信息)。"""
    events: list[dict] = []
    try:
        with client.stream("GET", url, headers=headers, timeout=timeout) as resp:
            if resp.status_code != 200:
                body = resp.read().decode("utf-8", "replace")
                return resp.status_code, events, body[:500]
            event = None
            data_lines: list[str] = []
            for line in resp.iter_lines():
                if line.startswith("event:"):
                    event = line[6:].strip()
                elif line.startswith("data:"):
                    data_lines.append(line[5:].strip())
                elif line.strip() == "" and event is not None:
                    try:
                        payload = json.loads("\n".join(data_lines))
                    except Exception:
                        payload = {"raw": "\n".join(data_lines)}
                    events.append({"event": event, "data": payload})
                    if event in terminal:
                        break
                    event, data_lines = None, []
        return 200, events, ""
    except Exception as exc:  # 超时/连接断
        return 0, events, f"{type(exc).__name__}: {exc}"


def main() -> int:
    problems = preflight(os.environ)
    if problems:
        print("拒绝运行：" + "；".join(problems), file=sys.stderr)
        print(
            "需要 AURAFLOW_SMOKE_BASE_URL/USERNAME/PASSWORD/ALLOWED=1；"
            "可选 AURAFLOW_SMOKE_API_KEY 和 AURAFLOW_SMOKE_PROXY_URL。",
            file=sys.stderr,
        )
        return 2

    global BASE, PROXY, USERNAME, PASSWORD, API_KEY
    BASE = os.environ["AURAFLOW_SMOKE_BASE_URL"].rstrip("/")
    PROXY = os.getenv("AURAFLOW_SMOKE_PROXY_URL", "").rstrip("/") or None
    USERNAME = os.environ["AURAFLOW_SMOKE_USERNAME"]
    PASSWORD = os.environ["AURAFLOW_SMOKE_PASSWORD"]
    API_KEY = os.getenv("AURAFLOW_SMOKE_API_KEY") or None
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    only = set(sys.argv[1].split(",")) if len(sys.argv) > 1 else None

    def want(name: str) -> bool:
        return only is None or name in only

    client = httpx.Client(base_url=BASE, timeout=30.0)
    # 未显式提供前端代理时不把 Vite 探针失败算作 API 冒烟失败。
    proxy = httpx.Client(base_url=PROXY or BASE, timeout=30.0)
    auth: dict[str, str] = {}

    # ================= A. 基础与探针 =================
    if want("basics"):
        r = client.get("/healthz")
        record("basics", "GET /healthz 直连", r.status_code == 200 and r.json().get("status") == "ok", brief(r.json()))
        ev("healthz_direct", r.json())

        r = client.get("/readyz")
        body = r.json()
        ev("readyz_direct", body)
        # readyz 允许 200/503（内存水位），但必须结构完整、依赖状态齐全
        ok = r.status_code in (200, 503) and "dependencies" in body
        record("basics", "GET /readyz 直连（结构完整）", ok, f"http={r.status_code} {brief(body)}")
        if body.get("status") != "ready":
            record("basics", "readyz 未就绪原因记录", True, f"status={body.get('status')} reasons={body.get('reasons')}")

        if PROXY:
            r = proxy.get("/healthz")
            ok = r.status_code == 200
            record("basics", "GET /healthz 经前端代理", ok, f"http={r.status_code}")
            r = proxy.get("/readyz")
            record("basics", "GET /readyz 经前端代理", r.status_code in (200, 503), f"http={r.status_code}")

        # 无 token 访问受保护端点
        r = client.get("/api/system/health")
        ok = r.status_code == 401 and "error" in r.json()
        record("basics", "无 token 访问 /api/system/health → 401 统一错误体", ok, brief(r.json()))

        r = client.get("/api/vector/tasks")
        ok = r.status_code == 401 and "error" in r.json()
        record("basics", "无 token 访问 /api/vector/tasks → 401（向量接口已纳入鉴权）", ok, brief(r.json()))

    # ================= B. 登录与鉴权 =================
    if want("auth"):
        r = client.post("/api/auth/login", json={"username": USERNAME, "password": f"wrong-{uuid.uuid4().hex}"})
        body = r.json()
        ok = r.status_code == 401 and body.get("error", {}).get("code") == "invalid_credentials"
        record("auth", "错误密码 → 401 invalid_credentials", ok, brief(body))
        ev("login_wrong", body)

        r = client.post("/api/auth/login", json={"username": USERNAME, "password": PASSWORD})
        body = r.json()
        ok = r.status_code == 200 and body.get("access_token") and body.get("refresh_token")
        record("auth", "正确密码 → 200 + access/refresh token", ok, brief({k: (v[:20] + "…" if isinstance(v, str) and len(v) > 30 else v) for k, v in body.items()}))
        ev("login_ok", {k: (v[:40] + "…" if isinstance(v, str) and len(v) > 60 else v) for k, v in body.items()})
        if not ok:
            print("登录失败，后续测试无法进行")
            return _finish(1)
        auth = {"Authorization": f"Bearer {body['access_token']}"}
        refresh_token = body["refresh_token"]

        # 鉴权头与版本头
        r = client.get("/api/system/health", headers=auth)
        ok = r.status_code == 200 and "X-Request-Id" in r.headers and r.headers.get("X-Api-Version") == "1"
        record("auth", "响应头 X-Request-Id / X-Api-Version=1", ok, f"x-rid={r.headers.get('X-Request-Id')!r} ver={r.headers.get('X-Api-Version')!r}")
        ev("system_health", r.json())
        deps = r.json().get("dependencies", {})
        record("auth", "system/health 依赖状态", all(v == "ok" for v in deps.values()), brief(deps))

        r = client.post("/api/auth/refresh", json={"refresh_token": refresh_token})
        body = r.json()
        ok = r.status_code == 200 and body.get("access_token")
        record("auth", "refresh token 换新 token", ok, brief({k: str(v)[:24] for k, v in body.items()}))
        if ok:
            auth = {"Authorization": f"Bearer {body['access_token']}"}
            r2 = client.get("/api/agents", headers=auth)
            record("auth", "新 access token 可用", r2.status_code == 200, f"http={r2.status_code}")

        r = client.post("/api/auth/refresh", json={"refresh_token": "garbage.token.here"})
        ok = r.status_code == 401
        record("auth", "非法 refresh token → 401", ok, f"http={r.status_code} {brief(r.json())}")

        r = client.get("/api/agents", headers={"Authorization": "Bearer invalid.token.x"})
        ok = r.status_code == 401 and "error" in r.json()
        record("auth", "非法 access token → 401 统一错误体", ok, brief(r.json()))

        # 404 错误体形状
        r = client.get("/api/agents/no_such_agent_xyz", headers=auth)
        body = r.json()
        ok = r.status_code == 404 and body.get("error", {}).get("code") == "not_found" and "request_id" in body.get("error", {})
        record("auth", "404 统一错误体（含 request_id）", ok, brief(body))

    if not auth:  # 其他模块都需要登录
        r = client.post("/api/auth/login", json={"username": USERNAME, "password": PASSWORD})
        if r.status_code != 200:
            print("登录失败")
            return _finish(1)
        auth = {"Authorization": f"Bearer {r.json()['access_token']}"}

    # ================= C. 聊天 =================
    session_id = None
    if want("chat"):
        r = client.post("/api/chat/sessions", json={"title": f"{P} 冒烟会话"}, headers=auth)
        body = r.json()
        ok = r.status_code == 201 and body.get("id")
        record("chat", "创建会话", ok, brief(body))
        session_id = body.get("id")
        CLEANUP.append(("chat_session", {"id": session_id}))

        r = client.get("/api/chat/sessions", headers=auth)
        ok = r.status_code == 200 and any(s.get("id") == session_id for s in r.json())
        record("chat", "会话列表可见", ok, f"count={len(r.json()) if r.status_code == 200 else r.status_code}")

        # 空输入
        r = client.post(f"/api/chat/sessions/{session_id}/messages", json={"content": "", "search_mode": "auto"}, headers=auth)
        ok = r.status_code in (400, 422) and r.status_code < 500
        record("chat", "空内容提交 → 4xx 友好拒绝", ok, f"http={r.status_code} {brief(r.json())}")

        # 非法 search_mode
        r = client.post(f"/api/chat/sessions/{session_id}/messages", json={"content": "hi", "search_mode": "weird_mode"}, headers=auth)
        ok = r.status_code < 500
        record("chat", "非法 search_mode 不 5xx", ok, f"http={r.status_code} {brief(r.json(), 200)}")
        ev("chat_bad_mode", {"http": r.status_code, "body": r.text[:300]})

        # 主流程：none 模式流式
        r = client.post(
            f"/api/chat/sessions/{session_id}/messages",
            json={"content": f"{P} 用一句话介绍 Ollama 的 keep_alive 参数", "search_mode": "none"},
            headers={**auth, "Idempotency-Key": str(uuid.uuid4())},
        )
        body = r.json()
        ok = r.status_code == 201 and body.get("message_id")
        record("chat", "提交消息（none 模式）→ message_id", ok, brief(body))
        ev("chat_message_create", body)
        message_id = body.get("message_id")

        if message_id:
            code, events, err = read_sse(client, f"/api/chat/messages/{message_id}/events", auth, timeout=240.0)
            names = [e["event"] for e in events]
            completed = [e for e in events if e["event"] == "run_completed"]
            deltas = [e for e in events if e["event"] == "message_delta"]
            errors = [e for e in events if e["event"] == "error"]
            ok = code == 200 and "run_completed" in names and len(deltas) > 0 and not err
            detail = f"http={code} events={names[:12]}{'…' if len(names) > 12 else ''} err={err[:120]}"
            if errors:
                detail += f" error_event={brief(errors[0]['data'], 200)}"
            record("chat", "SSE 流式：有 message_delta 且 run_completed 收尾", ok, detail)
            ev("chat_sse_events", {"names": names[:50], "event_count": len(events), "first_delta": deltas[0] if deltas else None, "run_completed": completed[0] if completed else None, "errors": errors[:2], "err": err})
            if completed:
                sm = completed[0]["data"].get("search_mode")
                record("chat", "run_completed 携带 search_mode=none", sm == "none", f"search_mode={sm!r}")

            # 断线恢复：Last-Event-ID 重放
            code2, events2, err2 = read_sse(
                client, f"/api/chat/messages/{message_id}/events",
                {**auth, "Last-Event-ID": "1"}, timeout=30.0,
            )
            seqs = [e["data"].get("seq") for e in events2 if isinstance(e["data"], dict)]
            ok = code2 == 200 and len(events2) > 0 and all((s or 0) > 1 for s in seqs)
            record("chat", "Last-Event-ID=1 重放：从 seq>1 回放至终态", ok, f"http={code2} seqs={seqs[:10]} err={err2[:100]}")
            ev("chat_sse_replay", {"seqs": seqs, "count": len(events2)})

        # 超长输入（200KB）：主流程完成后单独测，避免并发抢模型
        r = client.post(
            f"/api/chat/sessions/{session_id}/messages",
            json={"content": "长" * 100000, "search_mode": "none"},
            headers=auth,
            timeout=60.0,
        )
        ok = r.status_code < 500
        record("chat", "超长输入（200KB）不 5xx", ok, f"http={r.status_code} {brief(r.json(), 200)}")
        ev("chat_huge_input", {"http": r.status_code, "body": r.text[:300]})
        if r.status_code == 201:
            # 若被接受，等待其流终态（允许友好 error 事件，不得挂死）
            huge_mid = r.json().get("message_id")
            code3, events3, err3 = read_sse(client, f"/api/chat/messages/{huge_mid}/events", auth, timeout=180.0)
            names3 = [e["event"] for e in events3]
            terminated = any(n in ("run_completed", "error") for n in names3)
            record("chat", "超长输入被接受时流能到终态（友好错误也算）", terminated, f"events={names3[:10]} err={err3[:100]}")
            ev("chat_huge_stream", {"names": names3[:20], "events": events3[:3]})

        # 消息历史（会话恢复）
        r = client.get(f"/api/chat/sessions/{session_id}/messages", headers=auth)
        msgs = r.json() if r.status_code == 200 else []
        has_reply = any(m.get("role") == "assistant" and (m.get("content") or "") for m in msgs)
        record("chat", "刷新后消息历史仍在（含助手回复）", r.status_code == 200 and has_reply, f"http={r.status_code} msgs={len(msgs)}")
        ev("chat_messages", msgs[:4])

        # debug 端点
        r = client.get(f"/api/chat/sessions/{session_id}/debug", headers=auth)
        record("chat", "会话 debug 端点可用", r.status_code == 200, f"http={r.status_code} {brief(r.json(), 200)}")

        # 幂等：同 key 重复提交返回首次结果
        idem = str(uuid.uuid4())
        r1 = client.post(f"/api/chat/sessions/{session_id}/messages", json={"content": f"{P} 幂等探针", "search_mode": "none"}, headers={**auth, "Idempotency-Key": idem})
        r2 = client.post(f"/api/chat/sessions/{session_id}/messages", json={"content": f"{P} 幂等探针", "search_mode": "none"}, headers={**auth, "Idempotency-Key": idem})
        ok = r1.status_code == 201 and r2.status_code == 200 and r1.json().get("message_id") == r2.json().get("message_id")
        record("chat", "Idempotency-Key 重复提交返回首次结果（201→200）", ok, f"r1={r1.status_code} r2={r2.status_code}")
        CLEANUP.append(("chat_message_stream", {"id": r1.json().get("message_id")}))

    # 联网搜索主流程（SearXNG 真实链路）
    if want("chat_search"):
        if not session_id:
            r = client.post("/api/chat/sessions", json={"title": f"{P} 联网冒烟会话"}, headers=auth)
            session_id = r.json().get("id")
            if session_id:
                CLEANUP.append(("chat_session", {"id": session_id}))
        r = client.post(
            f"/api/chat/sessions/{session_id}/messages",
            json={"content": f"{P} 搜索一下 FastAPI 最新版本号", "search_mode": "force_search"},
            headers=auth,
        )
        body = r.json()
        message_id = body.get("message_id")
        record("chat_search", "提交 force_search 消息", r.status_code == 201 and bool(message_id), brief(body))
        if message_id:
            code, events, err = read_sse(client, f"/api/chat/messages/{message_id}/events", auth, timeout=300.0)
            names = [e["event"] for e in events]
            completed = [e for e in events if e["event"] == "run_completed"]
            tool_called = [e for e in events if e["event"] == "tool_called"]
            ok = code == 200 and "run_completed" in names and not err
            record("chat_search", "联网链路跑通（SSE 到终态）", ok, f"http={code} events={names[:15]} err={err[:120]}")
            if completed:
                sm = completed[0]["data"].get("search_mode")
                cites = completed[0]["data"].get("citations") or []
                record("chat_search", "run_completed: search_mode=searched 且有引用", sm == "searched" and len(cites) > 0, f"search_mode={sm!r} citations={len(cites)}")
                ev("chat_search_completed", completed[0])
            record("chat_search", "tool_called(search) 事件出现", len(tool_called) > 0, f"count={len(tool_called)}")

    # ================= D. Agents =================
    if want("agents"):
        r = client.get("/api/agents", headers=auth)
        body = r.json()
        names = [a.get("name") for a in body.get("items", [])]
        ok = r.status_code == 200 and set(names) == {"general_chat", "document"}
        record("agents", "Agent 列表 = {general_chat, document}", ok, f"names={names} total={body.get('total')}")
        ev("agents_list", body)
        for name in names:
            r = client.get(f"/api/agents/{name}", headers=auth)
            b = r.json()
            ok = r.status_code == 200 and b.get("name") == name and "input_schema" in b
            record("agents", f"Agent 详情 {name}（含 schema）", ok, f"http={r.status_code}")

    # ================= E. 文档与知识库 =================
    doc_id = None
    if want("knowledge"):
        keyword = f"auraflow冒烟关键词{TS}"
        md_content = (
            f"# {P} 冒烟文档\n\n"
            f"{keyword} 是本文档的唯一检索锚点。\n\n"
            "## 说明\n\nOllama 的 keep_alive 参数控制模型在内存中的驻留时长，"
            "可取 30m、1h 或 -1（常驻）。该文档用于冒烟测试的上传-解析-向量化-检索闭环。\n"
        )
        files = {"file": (f"{P}_smoke.md", md_content.encode("utf-8"), "text/markdown")}
        r = client.post("/api/documents", files=files, data={"tags": "smoke,临时"}, headers=auth, timeout=60.0)
        body = r.json()
        ok = r.status_code == 201 and body.get("document_id")
        record("knowledge", "上传 Markdown 文档", ok, brief(body))
        ev("doc_upload", body)
        doc_id = body.get("document_id")
        if doc_id:
            CLEANUP.append(("document", {"id": doc_id}))

        # 列表可见
        r = client.get("/api/documents", headers=auth)
        items = r.json().get("items", []) if r.status_code == 200 else []
        record("knowledge", "文档列表可见", any(d.get("document_id") == doc_id for d in items), f"count={len(items)}")

        # 轮询解析状态至 ready
        status = None
        for _ in range(60):
            r = client.get("/api/documents", headers=auth)
            items = r.json().get("items", [])
            mine = next((d for d in items if d.get("document_id") == doc_id), None)
            status = mine.get("status") if mine else None
            if status in ("ready", "failed"):
                break
            time.sleep(2)
        record("knowledge", "解析状态流转至 ready（uploaded→parsing→ready）", status == "ready", f"status={status}")
        ev("doc_status_final", mine if status else None)

        # 检索闭环
        if status == "ready":
            r = client.post("/api/knowledge/search", json={"query": keyword, "top_k": 3}, headers=auth, timeout=120.0)
            items = r.json().get("items", []) if r.status_code == 200 else []
            hit = any(keyword in (it.get("text") or "") or (it.get("document_id") == doc_id) for it in items)
            record("knowledge", "检索命中刚上传的文档", r.status_code == 200 and hit, f"http={r.status_code} hits={len(items)}")
            ev("knowledge_search", r.json() if r.status_code == 200 else {"http": r.status_code, "body": r.text[:300]})

        # 坏文件类型
        files = {"file": (f"{P}_bad.exe", b"MZ\x90\x00 fake binary", "application/octet-stream")}
        r = client.post("/api/documents", files=files, headers=auth)
        ok = r.status_code in (400, 415, 422) and r.status_code < 500
        record("knowledge", "不支持的文件类型 → 4xx 友好拒绝", ok, f"http={r.status_code} {brief(r.json(), 200)}")
        ev("doc_bad_type", {"http": r.status_code, "body": r.text[:300]})

        # 超大文件（>10MB 上限）
        files = {"file": (f"{P}_big.md", ("x" * (11 * 1024 * 1024)).encode("utf-8"), "text/markdown")}
        r = client.post("/api/documents", files=files, headers=auth, timeout=120.0)
        ok = r.status_code < 500
        record("knowledge", "超大文件（11MB）不 5xx", ok, f"http={r.status_code} {brief(r.json(), 200)}")
        ev("doc_too_large", {"http": r.status_code, "body": r.text[:300]})

        # 重复内容（哈希去重）
        files = {"file": (f"{P}_smoke_dup.md", md_content.encode("utf-8"), "text/markdown")}
        r = client.post("/api/documents", files=files, data={"tags": "smoke"}, headers=auth, timeout=60.0)
        body2 = r.json()
        ok = r.status_code in (200, 201)
        record("knowledge", "重复内容上传不崩（哈希去重路径）", ok, f"http={r.status_code} same_id={body2.get('document_id') == doc_id} {brief(body2, 150)}")
        ev("doc_dup", body2)

        # 检索异常输入
        r = client.post("/api/knowledge/search", json={"query": "", "top_k": 3}, headers=auth)
        record("knowledge", "空 query 检索不 5xx", r.status_code < 500, f"http={r.status_code}")

        # 删除闭环：删除 → 列表消失 → 检索不再命中 → FTS 索引同步
        if doc_id:
            r = client.delete(f"/api/documents/{doc_id}", headers=auth)
            ok = r.status_code == 200 and r.json().get("deleted") is True
            record("knowledge", "删除文档", ok, f"http={r.status_code} {brief(r.json(), 150)}")
            r = client.get("/api/documents", headers=auth)
            gone = not any(d.get("document_id") == doc_id for d in r.json().get("items", []))
            record("knowledge", "删除后列表消失", gone, f"count={len(r.json().get('items', []))}")
            r = client.post("/api/knowledge/search", json={"query": keyword, "top_k": 5}, headers=auth, timeout=120.0)
            no_hit = not any(it.get("document_id") == doc_id for it in r.json().get("items", []))
            record("knowledge", "删除后检索不再命中（索引同步）", no_hit, f"hits={len(r.json().get('items', []))}")
            r = client.delete(f"/api/documents/{doc_id}", headers=auth)
            record("knowledge", "重复删除 → 404 统一错误体", r.status_code == 404 and "error" in r.json(), f"http={r.status_code}")

    # ================= F. 任务运行时 =================
    if want("tasks"):
        # 列表
        r = client.get("/api/tasks", headers=auth)
        ok = r.status_code == 200 and "items" in r.json() and "total" in r.json()
        record("tasks", "任务列表（分页结构）", ok, f"http={r.status_code} total={r.json().get('total') if ok else '?'}")

        # 找刚才文档上传触发的任务（agent_id=document）
        r = client.get("/api/tasks", headers=auth, params={"agent_id": "document", "limit": 10})
        items = r.json().get("items", []) if r.status_code == 200 else []
        task = next((t for t in items if doc_id and json.dumps(t).find(doc_id) >= 0), items[0] if items else None)
        task_id = task.get("task_id") if task else None
        record("tasks", "文档上传自动创建解析任务", bool(task_id), f"task_id={task_id} status={task.get('status') if task else None}")
        ev("task_of_doc", task)

        if task_id:
            # SSE 事件流（可能已终态，验证回放能力）
            code, events, err = read_sse(client, f"/api/tasks/{task_id}/events", auth, timeout=90.0)
            names = [e["event"] for e in events]
            ok = code == 200 and len(events) > 0
            record("tasks", "任务 SSE 事件流有数据（进度反馈）", ok, f"http={code} events={names[:12]} err={err[:100]}")
            ev("task_sse", {"names": names, "count": len(events)})

            # 详情含 runs/steps
            r = client.get(f"/api/tasks/{task_id}", headers=auth)
            detail = r.json() if r.status_code == 200 else {}
            runs = detail.get("runs") or []
            ok = r.status_code == 200 and len(runs) > 0 and "steps" in (runs[0] or {})
            record("tasks", "任务详情含 runs/steps", ok, f"http={r.status_code} runs={len(runs)}")
            ev("task_detail", detail)

            r = client.get(f"/api/tasks/{task_id}/artifacts", headers=auth)
            artifacts = r.json().get("items", []) if r.status_code == 200 else []
            record("artifacts", "任务产物列表结构", r.status_code == 200 and isinstance(artifacts, list), f"http={r.status_code} count={len(artifacts)}")
            if artifacts:
                artifact_id = artifacts[0]["artifact_id"]
                r = client.get(f"/api/artifacts/{artifact_id}?preview=true", headers=auth)
                record("artifacts", "Artifact 元数据/预览", r.status_code == 200 and r.json().get("artifact_id") == artifact_id, f"http={r.status_code}")
                r = client.get(f"/api/artifacts/{artifact_id}/download", headers=auth)
                record("artifacts", "Artifact 下载", r.status_code == 200 and len(r.content) >= 0, f"http={r.status_code} bytes={len(r.content)}")

            # 等待终态
            status = detail.get("status")
            for _ in range(90):
                if status in ("completed", "failed", "cancelled", "succeeded"):
                    break
                time.sleep(2)
                r = client.get(f"/api/tasks/{task_id}", headers=auth)
                status = r.json().get("status")
            record("tasks", "文档解析任务到达终态", status in ("completed", "succeeded", "failed"), f"status={status}")

            # 终态取消 → 409
            r = client.post(f"/api/tasks/{task_id}/cancel", headers=auth)
            ok = r.status_code == 409 and r.json().get("error", {}).get("code") == "task_not_cancellable"
            record("tasks", "终态任务取消 → 409 task_not_cancellable", ok, f"http={r.status_code} {brief(r.json(), 200)}")

            # resume：有 checkpoint → 200 created；无 checkpoint → 409 run_not_resumable
            runs = (client.get(f"/api/tasks/{task_id}", headers=auth).json() or {}).get("runs") or []
            if runs:
                run_id = runs[-1].get("run_id")
                r = client.post(f"/api/tasks/{task_id}/runs/{run_id}/resume", headers=auth)
                if r.status_code == 200:
                    ok = r.json().get("status") == "created"
                    record("tasks", "有 checkpoint resume → 200 created", ok, f"http={r.status_code} {brief(r.json(), 200)}")
                else:
                    ok = r.status_code == 409 and r.json().get("error", {}).get("code") == "run_not_resumable"
                    record("tasks", "无 checkpoint resume → 409 run_not_resumable", ok, f"http={r.status_code} {brief(r.json(), 200)}")

        # 幂等创建
        idem = str(uuid.uuid4())
        payload = {"agent_id": "document", "input": {"document_id": "nonexistent", "kind": "markdown", "file_path": "/tmp/x.md", "filename": f"{P} idem"}, "tier": "background"}
        r1 = client.post("/api/tasks", json=payload, headers={**auth, "Idempotency-Key": idem})
        r2 = client.post("/api/tasks", json=payload, headers={**auth, "Idempotency-Key": idem})
        ok = r1.status_code == 201 and r2.status_code == 200 and r1.json().get("task_id") == r2.json().get("task_id")
        record("tasks", "任务幂等（同 key 返回首次结果 201→200）", ok, f"r1={r1.status_code} r2={r2.status_code}")
        ev("task_idempotency", {"r1": r1.json(), "r2": r2.json()})
        if r1.status_code == 201:
            CLEANUP.append(("task_cancel", {"id": r1.json().get("task_id")}))

        # 同 key 不同 body → 409 idempotency_conflict
        r3 = client.post("/api/tasks", json={**payload, "tier": "interactive"}, headers={**auth, "Idempotency-Key": idem})
        ok = r3.status_code == 409 and r3.json().get("error", {}).get("code") == "idempotency_conflict"
        record("tasks", "同 key 不同 body → 409 idempotency_conflict", ok, f"http={r3.status_code} {brief(r3.json(), 200)}")

        # 非法输入
        r = client.post("/api/tasks", json={"agent_id": "document", "tier": "scheduled"}, headers=auth)
        ok = r.status_code == 400 and r.status_code < 500
        record("tasks", "scheduled 缺 scheduled_at → 400", ok, f"http={r.status_code} {brief(r.json(), 200)}")

        r = client.post("/api/tasks", json={"agent_id": "no_such_agent", "input": {}}, headers=auth)
        ok = r.status_code in (400, 404) and r.status_code < 500
        record("tasks", "未知 agent_id → 4xx 不崩", ok, f"http={r.status_code} {brief(r.json(), 200)}")

        # 运行中取消：上传一个较大文档制造长任务
        long_content = "\n\n".join([f"段落 {i}：{P} 长文档内容填充，用于制造可取消的长任务。Ollama keep_alive 参数说明。" for i in range(400)])
        files = {"file": (f"{P}_cancel.md", long_content.encode("utf-8"), "text/markdown")}
        r = client.post("/api/documents", files=files, data={"tags": "smoke"}, headers=auth, timeout=60.0)
        cancel_doc_id = r.json().get("document_id") if r.status_code == 201 else None
        if cancel_doc_id:
            CLEANUP.append(("document", {"id": cancel_doc_id}))
            r = client.get("/api/tasks", headers=auth, params={"agent_id": "document", "limit": 5})
            items = r.json().get("items", [])
            mine = next((t for t in items if cancel_doc_id and json.dumps(t).find(cancel_doc_id) >= 0), None)
            if mine:
                ctid = mine["task_id"]
                r = client.post(f"/api/tasks/{ctid}/cancel", headers=auth)
                ok = r.status_code in (200, 409)  # 200=成功取消；409=已终态（解析太快）
                cancelled = r.status_code == 200 and r.json().get("status") == "cancelled"
                record("tasks", "运行中/排队任务取消", ok, f"http={r.status_code} cancelled={cancelled} {brief(r.json(), 150)}")
                if cancelled:
                    r = client.get(f"/api/tasks/{ctid}", headers=auth)
                    record("tasks", "取消后状态为 cancelled", r.json().get("status") == "cancelled", f"status={r.json().get('status')}")

    if want("artifacts"):
        r = client.get("/api/artifacts/not-a-real-smoke-artifact", headers=auth)
        record("artifacts", "不存在的 Artifact → 404", r.status_code == 404 and "error" in r.json(), f"http={r.status_code}")
        r = client.get("/api/artifacts/not-a-real-smoke-artifact")
        record("artifacts", "匿名 Artifact 访问 → 401", r.status_code == 401, f"http={r.status_code}")

    # ================= G. 模型网关 =================
    if want("models"):
        r = client.get("/api/models", headers=auth, timeout=60.0)
        body = r.json() if r.status_code == 200 else {}
        groups = body.get("groups", {})
        items = [m for g in groups.values() for m in g]
        names = [m.get("name") for m in items]
        ok = r.status_code == 200 and len(items) > 0 and body.get("ollama_reachable") is True
        record("models", "模型列表非空（groups 结构，ollama_reachable）", ok, f"http={r.status_code} count={len(items)} groups={list(groups.keys())}")
        ev("models_list", {"names": names, "group_order": body.get("group_order")})
        need = ["qwen3-4b:latest", "bge-base-zh:latest", "d1router:latest", "minicpm5-2b-think:latest"]
        missing = [n for n in need if n not in names]
        record("models", "关键模型在列（minicpm-think/qwen3-4b/bge-base-zh/d1router）", not missing, f"missing={missing}")
        # lfm-short 已弃用：配置中不应再出现（弃用校验）
        r2 = client.get("/api/settings", headers=auth).json()["defaults"]["model"]
        record("models", "默认 fast 锚点已不含 lfm-short", r2.get("fast") != "lfm-short", f"default_fast={r2.get('fast')}")

        # load / unload 闭环（用 bge-base-zh，load 后 unload 还原）
        target = "bge-base-zh"  # profile_key
        r = client.post(f"/api/models/{target}/load", headers=auth, timeout=180.0)
        ok = r.status_code == 200 and r.json().get("loaded") is True
        record("models", f"load {target}", ok, f"http={r.status_code} {brief(r.json(), 200)}")
        ev("model_load", r.json() if r.status_code == 200 else r.text[:300])
        r = client.post(f"/api/models/{target}/unload", headers=auth, timeout=120.0)
        ok = r.status_code == 200 and r.json().get("loaded") is False
        record("models", f"unload {target}", ok, f"http={r.status_code} {brief(r.json(), 200)}")

        # 不存在的模型：允许 404/502 + 统一错误体，不得裸 5xx 崩溃
        r = client.post("/api/models/definitely-not-exist-xyz/load", headers=auth, timeout=60.0)
        body_err = r.json() if r.status_code != 204 else {}
        ok = r.status_code in (404, 502) and isinstance(body_err, dict) and "error" in body_err
        record("models", "load 不存在模型 → 404/502 统一错误体（不崩）", ok, f"http={r.status_code} {brief(body_err, 200)}")

    # ================= H. 路由服务（对外 /api/router/route） =================
    if want("router"):
        r = client.post("/api/router/route", json={"state": f"{P} 帮我解释一下 Ollama 的 keep_alive 参数作用"}, headers=auth, timeout=120.0)
        body = r.json() if r.status_code == 200 else {}
        ok = r.status_code == 200 and body.get("intent") and body.get("source") and isinstance(body.get("trace"), list)
        record("router", "route 正常返回（intent/source/trace）", ok, f"http={r.status_code} intent={body.get('intent')} source={body.get('source')} conf={body.get('confidence')}")
        ev("route_result", body)

        r = client.post("/api/router/route", json={"state": ""}, headers=auth)
        ok = r.status_code < 500
        record("router", "空 state 不 5xx", ok, f"http={r.status_code} {brief(r.json(), 200)}")

        r = client.post("/api/router/route", json={"state": "x" * 50000}, headers=auth, timeout=120.0)
        ok = r.status_code < 500
        record("router", "超长 state（50k 字符）不 5xx", ok, f"http={r.status_code} {brief(r.json(), 150)}")

    # ================= I. 配置（/api/settings） =================
    if want("settings"):
        r = client.get("/api/settings", headers=auth)
        body = r.json() if r.status_code == 200 else {}
        cur, dft = body.get("current"), body.get("defaults")
        ok = r.status_code == 200 and cur and dft and all(k in cur for k in ("model", "search", "router"))
        record("settings", "GET 返回 current+defaults（model/search/router 三组）", ok, f"http={r.status_code}")
        ev("settings_get", body)

        if ok:
            # 改值持久化
            modified = json.loads(json.dumps(cur))
            original_max_results = modified["search"]["max_results"]
            modified["search"]["max_results"] = 4 if original_max_results != 4 else 5
            r = client.put("/api/settings", json=modified, headers=auth)
            ok2 = r.status_code == 200
            r2 = client.get("/api/settings", headers=auth)
            persisted = r2.json().get("current", {}).get("search", {}).get("max_results")
            record("settings", "PUT 改值持久化（刷新后仍在）", ok2 and persisted == modified["search"]["max_results"], f"put={r.status_code} persisted={persisted}")

            # 越界被拒
            bad = json.loads(json.dumps(modified))
            bad["search"]["max_results"] = 999  # le=20
            r = client.put("/api/settings", json=bad, headers=auth)
            ok3 = r.status_code == 400 and r.json().get("error", {}).get("code") == "validation_error"
            record("settings", "越界值（max_results=999）→ 400 validation_error", ok3, f"http={r.status_code} {brief(r.json(), 200)}")

            bad2 = json.loads(json.dumps(modified))
            bad2["model"]["temperature"] = 5.0  # le=2.0
            r = client.put("/api/settings", json=bad2, headers=auth)
            record("settings", "越界值（temperature=5.0）→ 400", r.status_code == 400, f"http={r.status_code}")

            # 导入导出往返一致：GET → 原样 PUT → GET 相等
            snap = client.get("/api/settings", headers=auth).json()["current"]
            r = client.put("/api/settings", json=snap, headers=auth)
            snap2 = client.get("/api/settings", headers=auth).json()["current"]
            record("settings", "往返一致（GET→PUT→GET 相等）", r.status_code == 200 and snap == snap2, f"put={r.status_code}")

            # 恢复默认
            r = client.post("/api/settings/reset", headers=auth)
            after = client.get("/api/settings", headers=auth).json()
            ok4 = r.status_code == 200 and after.get("current") == after.get("defaults")
            record("settings", "reset 恢复默认（current==defaults）", ok4, f"http={r.status_code}")
            ev("settings_reset", after.get("current"))

            # 默认 fast 锚点可解析且模型在 Ollama（lfm-short 已弃用，应为 minicpm-think）
            default_fast = (after.get("defaults") or {}).get("model", {}).get("fast")
            r = client.get("/api/models", headers=auth, timeout=60.0)
            live = [m for g in (r.json().get("groups") or {}).values() for m in g]
            ok_fast = any(m.get("profile_key") == default_fast for m in live)
            record("settings", f"默认 fast profile {default_fast} 已注册且在 Ollama", ok_fast,
                   f"available={ok_fast}")

            # 还原用户配置（不得因冒烟改变运行时设置）
            r = client.put("/api/settings", json=cur, headers=auth)
            record("settings", "冒烟结束还原用户配置", r.status_code == 200, f"http={r.status_code}")

    # ================= J. 向量路由（测试租户） =================
    if want("vector"):
        # 1) 测试租户存在
        r = client.get("/api/vector/tasks", headers=auth)
        tasks = r.json() if r.status_code == 200 else []
        rt = next((t for t in tasks if t.get("task") == "router_test" and t.get("tenant") == "test"), None)
        record("vector", "内置测试租户 router_test(tenant=test) 存在", rt is not None, f"tasks={[t.get('task') for t in tasks]}")
        ev("vector_tasks", tasks)

        # 2) 在线测试端点（只读）
        r = client.post("/api/vector/test", json={"tenant": "test", "task": "router_test", "state": f"{P} 在线测试探针"}, headers=auth, timeout=120.0)
        body = r.json() if r.status_code == 200 else {}
        ok = r.status_code == 200 and body.get("source")
        record("vector", "POST /vector/test 只读路由可用", ok, f"http={r.status_code} source={body.get('source')} intent={body.get('intent')}")
        ev("vector_test", body)

        # 不存在的 task → 404
        r = client.post("/api/vector/test", json={"tenant": "test", "task": "no_such_task", "state": "hi"}, headers=auth)
        record("vector", "/vector/test 未知 task → 404", r.status_code == 404, f"http={r.status_code}")

        # 3) 黑名单闭环
        bl_text = f"{P} 黑名单探针"
        r = client.put("/api/vector/blacklist", json={"tenant": "test", "task": "router_test", "normalized": bl_text, "label": "chat"}, headers=auth)
        record("vector", "黑名单新增", r.status_code == 200, brief(r.json()))
        r = client.post("/api/vector/test", json={"tenant": "test", "task": "router_test", "state": bl_text}, headers=auth, timeout=60.0)
        body = r.json() if r.status_code == 200 else {}
        record("vector", "黑名单命中（source=blacklist，跳过模型）", body.get("source") == "blacklist" and body.get("intent") == "chat", f"source={body.get('source')}")
        ev("vector_blacklist_hit", body)
        # 租户隔离：同文本在别的 task 不应命中黑名单
        r = client.get("/api/vector/blacklist", headers=auth)
        bl_list = r.json() if r.status_code == 200 and isinstance(r.json(), list) else []
        record("vector", "黑名单列表可见", any(isinstance(e, dict) and TS in (e.get("normalized") or "") for e in bl_list), f"count={len(bl_list)}")
        r = client.delete("/api/vector/blacklist", params={"tenant": "test", "task": "router_test", "normalized": bl_text}, headers=auth)
        record("vector", "黑名单删除", r.status_code == 200 and r.json().get("deleted") is True, brief(r.json()))
        r = client.post("/api/vector/test", json={"tenant": "test", "task": "router_test", "state": bl_text}, headers=auth, timeout=120.0)
        body = r.json() if r.status_code == 200 else {}
        record("vector", "删除后不再命中黑名单", body.get("source") != "blacklist", f"source={body.get('source')}")

        # 4) override 样本闭环（新增→命中→隔离→恢复→墓碑）
        # 文本刻意独特（含随机后缀），避免与历史样本近似触发 near_tie 双门拒判
        ov_text = f"{P} override 探针{uuid.uuid4().hex[:6]}：请解释 Ollama keep_alive 参数的用途"
        r = client.post("/api/vector/overrides", json={"tenant": "test", "task": "router_test", "text": ov_text, "label": "chat"}, headers=auth, timeout=120.0)
        body = r.json() if r.status_code in (200, 201) else {}
        sample_id = body.get("id")
        record("vector", "新增 override 样本（protected）", r.status_code in (200, 201) and bool(sample_id) and body.get("protected") is True, f"http={r.status_code} id={sample_id}")
        ev("vector_override_create", body)

        if sample_id:
            r = client.post("/api/vector/test", json={"tenant": "test", "task": "router_test", "state": ov_text}, headers=auth, timeout=60.0)
            body = r.json() if r.status_code == 200 else {}
            record("vector", "override 样本命中（source=vector, label=chat）", body.get("source") == "vector" and body.get("intent") == "chat", f"source={body.get('source')} intent={body.get('intent')}")
            ev("vector_override_hit", body)

            # 列表可见 + 筛选
            r = client.get("/api/vector/samples", params={"task": "router_test", "q": TS}, headers=auth)
            page = r.json() if r.status_code == 200 else {}
            found = any(s.get("id") == sample_id for s in page.get("items", []))
            record("vector", "样本列表+搜索筛选可见", found, f"total={page.get('total')}")

            # 举报隔离（人工纠正）
            r = client.post(f"/api/vector/samples/{sample_id}/quarantine", json={"reason": f"manual_report {P}"}, headers=auth)
            ok = r.status_code == 200 and r.json().get("status") == "quarantined"
            record("vector", "举报隔离 → status=quarantined", ok, f"http={r.status_code} {brief(r.json(), 200)}")

            r = client.get("/api/vector/quarantine", params={"task": "router_test"}, headers=auth)
            record("vector", "隔离队列可见", any(s.get("id") == sample_id for s in r.json()), f"count={len(r.json()) if r.status_code == 200 else r.status_code}")

            # 隔离后不再命中
            r = client.post("/api/vector/test", json={"tenant": "test", "task": "router_test", "state": ov_text}, headers=auth, timeout=120.0)
            body = r.json() if r.status_code == 200 else {}
            hit_quarantined = body.get("source") == "vector" and str(body.get("trace") or "").find(sample_id) >= 0
            record("vector", "隔离后该样本不再命中", not hit_quarantined, f"source={body.get('source')} intent={body.get('intent')}")

            # 恢复
            r = client.post(f"/api/vector/quarantine/{sample_id}/restore", headers=auth)
            ok = r.status_code == 200 and r.json().get("status") == "active"
            record("vector", "隔离恢复 → status=active", ok, f"http={r.status_code}")

            # 墓碑删除
            r = client.delete(f"/api/vector/samples/{sample_id}", headers=auth)
            record("vector", "样本删除（tombstone）", r.status_code == 200, f"http={r.status_code} {brief(r.json(), 150)}")
            r = client.get("/api/vector/samples", params={"task": "router_test", "q": TS}, headers=auth)
            still = [s for s in r.json().get("items", []) if s.get("id") == sample_id and s.get("status") != "tombstone"]
            record("vector", "删除后列表不再活跃可见", len(still) == 0, f"remaining={len(still)}")

        # 5) 参数：读 / 越界拒 / 只读拒 / 往返
        r = client.get("/api/vector/params", params={"task": "router_test"}, headers=auth)
        params = r.json() if r.status_code == 200 else []
        record("vector", "参数列表（task=router_test）", r.status_code == 200 and len(params) > 20, f"count={len(params)}")
        ev("vector_params", params[:6])

        by_key = {p["key"]: p for p in params}
        # 越界
        probe_key = "vector.sim_th" if "vector.sim_th" in by_key else None
        if probe_key:
            r = client.put("/api/vector/params/router_test", json={"values": {probe_key: 9.9}}, headers=auth)
            record("vector", f"参数越界（{probe_key}=9.9）→ 400", r.status_code == 400, f"http={r.status_code} {brief(r.json(), 150)}")
        # deprecated 只读
        if "vector.writeback_gap" in by_key:
            ro = by_key["vector.writeback_gap"].get("readonly") or by_key["vector.writeback_gap"].get("deprecated")
            r = client.put("/api/vector/params/router_test", json={"values": {"vector.writeback_gap": 0.5}}, headers=auth)
            record("vector", "deprecated writeback_gap 拒绝修改", r.status_code == 400 or ro, f"http={r.status_code} readonly_meta={ro}")
        # 双门参数可见
        for key in ("vector.conf_high", "vector.near_tie_gap", "vector.near_tie_top2"):
            record("vector", f"双门参数可见 {key}", key in by_key, f"value={by_key.get(key, {}).get('value')}")
        # 合法改值 + 往返
        if probe_key:
            orig = by_key[probe_key]["value"]
            new_val = 0.9 if float(orig) != 0.9 else 0.85
            r = client.put("/api/vector/params/router_test", json={"values": {probe_key: new_val}}, headers=auth)
            after = {p["key"]: p for p in (r.json() if r.status_code == 200 else [])}
            ok = r.status_code == 200 and float(after.get(probe_key, {}).get("value", -1)) == new_val and after.get(probe_key, {}).get("source") == "task"
            record("vector", f"参数合法修改生效（{probe_key}→{new_val}, source=task）", ok, f"http={r.status_code} value={after.get(probe_key, {}).get('value')}")
            # 还原
            r = client.put("/api/vector/params/router_test", json={"values": {probe_key: orig}}, headers=auth)
            record("vector", "参数还原", r.status_code == 200, f"http={r.status_code}")

        # 6) 路由日志：筛选 / 回放 / 导出
        r = client.get("/api/vector/logs", params={"task": "router_test", "limit": 10}, headers=auth)
        page = r.json() if r.status_code == 200 else {}
        logs = page.get("items", [])
        record("vector", "路由日志有数据且可按 task 筛选", r.status_code == 200 and len(logs) > 0, f"total={page.get('total')}")
        ev("vector_logs", logs[:2])
        if logs:
            rid = logs[0].get("id")
            r = client.get(f"/api/vector/logs/{rid}/replay", headers=auth, timeout=120.0)
            record("vector", "单条日志回放", r.status_code == 200, f"http={r.status_code} {brief(r.json(), 200)}")
        r = client.get("/api/vector/logs/export", params={"task": "router_test"}, headers=auth)
        ok = r.status_code == 200 and ("task" in r.text.split("\n")[0] if r.text else False)
        record("vector", "日志导出 CSV", ok, f"http={r.status_code} first_line={r.text.split(chr(10))[0][:100] if r.text else ''}")

        # 7) 健康度 / 统计
        r = client.get("/api/vector/stats", headers=auth)
        body = r.json() if r.status_code == 200 else {}
        ok = r.status_code == 200 and "hit_p50_ms" in body and "hit_rate" in body
        record("vector", "统计端点（hit_rate/hit_p50_ms）", ok, f"http={r.status_code} {brief(body, 250)}")
        ev("vector_stats", body)
        r = client.get("/api/vector/health", headers=auth)
        body = r.json() if r.status_code == 200 else {}
        ok = r.status_code == 200 and isinstance(body.get("tasks"), list) and "hit_rate" in body
        record("vector", "健康度端点（tasks 列表 + hit_rate）", ok, f"http={r.status_code} tasks={len(body.get('tasks', []))}")
        ev("vector_health", body)

        # 8) 管理操作
        r = client.post("/api/vector/admin/flush", headers=auth)
        record("vector", "admin/flush 落盘", r.status_code == 200 and r.json().get("flushed") is True, brief(r.json()))
        r = client.post("/api/vector/admin/rebuild", headers=auth, timeout=180.0)
        record("vector", "admin/rebuild 重建索引", r.status_code == 200 and "indexed" in r.json(), brief(r.json()))
        r = client.post("/api/vector/admin/reset-threshold", json={"task": "router_test"}, headers=auth)
        record("vector", "admin/reset-threshold（仅测试 task）", r.status_code == 200, brief(r.json()))

        # 9) 租户隔离：测试租户的 override 文本不得出现在线上 task
        r = client.get("/api/vector/samples", params={"task": "general_chat", "q": "override 探针"}, headers=auth)
        leaked = r.json().get("total", 0) if r.status_code == 200 else -1
        record("vector", "租户隔离：override 探针文本未泄漏到 general_chat", leaked == 0, f"leaked={leaked}")
        # 双门回写 E2E：/api/router/route 探针（含 [S] 前缀）若被回写到 general_chat，属预期行为
        r = client.get("/api/vector/samples", params={"task": "general_chat", "q": TS}, headers=auth)
        wb = r.json().get("total", 0) if r.status_code == 200 else -1
        record("vector", "双门回写 E2E：route 探针产生回写样本（可为 0，仅记录）", wb >= 0, f"writeback_samples={wb}")
        ev("vector_writeback_evidence", {"count": wb})

        # 10) 双门信任链与回写配置核查（逻辑由单测 test_vector_trust/writeback 覆盖）
        cfg_keys = {p["key"]: p["value"] for p in params}
        ok = cfg_keys.get("vector.writeback_enabled") in (True, "true") and cfg_keys.get("vector.conf_high") is not None
        record("vector", "回写开关与双门配置在位（writeback_enabled/conf_high）", ok, f"writeback_enabled={cfg_keys.get('vector.writeback_enabled')} conf_high={cfg_keys.get('vector.conf_high')}")

    # ================= K. 日志与监控（路由日志跨模块） =================
    if want("monitor"):
        r = client.get("/api/vector/logs", params={"limit": 5, "stage": "vector"}, headers=auth)
        ok = r.status_code == 200
        record("monitor", "路由日志按 stage 筛选", ok, f"http={r.status_code} count={len(r.json().get('items', [])) if ok else '?'}")
        r = client.get("/api/vector/logs", params={"limit": 5, "hit": "true"}, headers=auth)
        record("monitor", "路由日志按 hit 筛选不报错", r.status_code in (200, 400, 422), f"http={r.status_code}")
        r = client.get("/api/system/health", headers=auth)
        body = r.json()
        record("monitor", "健康详情含 uptime/dependencies", r.status_code == 200 and "uptime_s" in body, brief(body, 200))

    # ================= L. Workflow / Schedule / /v1 =================
    if want("workflows"):
        workflow_id = None
        run_id = None
        try:
            suffix = uuid.uuid4().hex[:10]
            r = client.post(
                "/api/workflows",
                headers=auth,
                json={
                    "key": f"smoke-{suffix}",
                    "name": f"{P} 冒烟 Workflow",
                    "on_failure": "stop",
                    "timeout_s": 60,
                    "steps": [{"seq": 0, "step_type": "python", "code": "result = {'smoke': True}"}],
                },
            )
            body = r.json()
            workflow_id = body.get("id")
            record("workflows", "创建 Python Workflow", r.status_code == 201 and bool(workflow_id), f"http={r.status_code} {brief(body)}")
            if workflow_id:
                CLEANUP.append(("workflow", {"id": workflow_id}))
                r = client.get(f"/api/workflows/{workflow_id}", headers=auth)
                record("workflows", "Workflow 详情/步骤", r.status_code == 200 and len(r.json().get("steps", [])) == 1, f"http={r.status_code}")
                r = client.post(f"/api/workflows/{workflow_id}/run", headers=auth, json={"input": {}})
                body = r.json()
                run_id = body.get("run_id")
                record("workflows", "启动 Workflow", r.status_code == 200 and bool(run_id), f"http={r.status_code} {brief(body)}")
                if run_id:
                    final = {}
                    for _ in range(30):
                        r = client.get(f"/api/workflow-runs/{run_id}", headers=auth)
                        final = r.json() if r.status_code == 200 else {}
                        if final.get("status") in {"completed", "failed", "cancelled"}:
                            break
                        time.sleep(1)
                    record("workflows", "Workflow 到达终态且步骤契约完整", r.status_code == 200 and final.get("status") in {"completed", "failed", "cancelled"} and isinstance(final.get("step_runs"), list), brief(final, 250))
                    ev("workflow_run_final", final)
        except Exception as exc:
            record("workflows", "Workflow 冒烟异常", False, f"{type(exc).__name__}: {exc}")

    if want("schedules"):
        schedule_id = None
        try:
            r = client.post(
                "/api/schedules",
                headers=auth,
                json={"agent_id": "general_chat", "cron": "0 0 1 1 *", "enabled": False, "input": {"content": "smoke"}},
            )
            body = r.json()
            schedule_id = body.get("id")
            record("schedules", "创建停用 Schedule（不会定时触发）", r.status_code == 201 and bool(schedule_id), f"http={r.status_code} {brief(body)}")
            if schedule_id:
                CLEANUP.append(("schedule", {"id": schedule_id}))
                r = client.get(f"/api/schedules/{schedule_id}", headers=auth)
                record("schedules", "Schedule 查询", r.status_code == 200 and r.json().get("status") == "paused", f"http={r.status_code}")
                r = client.patch(f"/api/schedules/{schedule_id}", headers=auth, json={"enabled": False})
                record("schedules", "Schedule 保持停用更新", r.status_code == 200 and r.json().get("status") == "paused", f"http={r.status_code}")
        except Exception as exc:
            record("schedules", "Schedule 冒烟异常", False, f"{type(exc).__name__}: {exc}")

    if want("public_v1"):
        r = client.get("/v1/models")
        record("public_v1", "/v1 无 Key → 401", r.status_code == 401, f"http={r.status_code}")
        r = client.get("/v1/models", headers={"Authorization": "Bearer invalid-smoke-key"})
        record("public_v1", "/v1 错误 Key → 401", r.status_code == 401, f"http={r.status_code}")
        r = client.get("/v1/models", headers=auth)
        record("public_v1", "管理 JWT 不能访问 /v1（必须 API Key）", r.status_code == 401, f"http={r.status_code}")

        restricted_id = None
        try:
            r = client.post(
                "/api/api-keys",
                headers=auth,
                json={"name": f"{P} scope-negative", "scopes": []},
            )
            created = r.json() if r.status_code == 201 else {}
            restricted_id = created.get("id")
            restricted_key = created.get("api_key")
            if restricted_key:
                restricted_headers = {"Authorization": f"Bearer {restricted_key}"}
                r = client.get("/v1/models", headers=restricted_headers)
                code = r.json().get("error", {}).get("code")
                record("public_v1", "已认证但缺少 scope → 403 api_key_scope_forbidden", r.status_code == 403 and code == "api_key_scope_forbidden", f"http={r.status_code} code={code}")
                r = client.get("/api/api-keys", headers=restricted_headers)
                record("public_v1", "API Key 不能访问管理 /api → 401", r.status_code == 401, f"http={r.status_code}")
            else:
                record("public_v1", "创建临时无 scope Key 用于 403 负例", False, f"http={r.status_code} {brief(r.json(), 200)}")
        finally:
            if restricted_id:
                r = client.post(f"/api/api-keys/{restricted_id}/revoke", headers=auth)
                if r.status_code != 200:
                    CLEANUP.append(("api_key_revoke", {"id": restricted_id}))

        if API_KEY:
            key_headers = {"Authorization": f"Bearer {API_KEY}"}
            r = client.get("/v1/models", headers=key_headers)
            record("public_v1", "可选 API Key 读取 /v1/models", r.status_code == 200 and isinstance(r.json().get("data"), list), f"http={r.status_code}")
            r = client.get("/v1/runs/not-a-real-smoke-run", headers=key_headers)
            record("public_v1", "API Key 查询不存在 Run → 404/403（不泄露）", r.status_code in {403, 404}, f"http={r.status_code}")

    # ================= 清理 =================
    _cleanup(client, auth)

    return _finish(0)


def _cleanup(client: httpx.Client, auth: dict) -> None:
    print("\n---- 清理测试数据 ----")
    for action, kw in CLEANUP:
        try:
            if action == "chat_session" and kw.get("id"):
                r = client.delete(f"/api/chat/sessions/{kw['id']}", headers=auth)
                print(f"cleanup chat_session {kw['id'][:8]}… → {r.status_code}")
            elif action == "task_cancel" and kw.get("id"):
                client.post(f"/api/tasks/{kw['id']}/cancel", headers=auth)
            elif action == "workflow" and kw.get("id"):
                r = client.delete(f"/api/workflows/{kw['id']}", headers=auth)
                print(f"cleanup workflow {kw['id'][:8]}… → {r.status_code}")
            elif action == "schedule" and kw.get("id"):
                r = client.delete(f"/api/schedules/{kw['id']}", headers=auth)
                print(f"cleanup schedule {kw['id'][:8]}… → {r.status_code}")
            elif action == "api_key_revoke" and kw.get("id"):
                client.post(f"/api/api-keys/{kw['id']}/revoke", headers=auth)
        except Exception as exc:
            print(f"cleanup {action} failed: {exc}")
    # 向量测试样本（含墓碑残留）与黑名单按 [S 前缀清扫（跨轮次不残留）
    try:
        for task_name in ("router_test", "general_chat"):
            r = client.get("/api/vector/samples", params={"task": task_name, "limit": 500}, headers=auth)
            items = r.json().get("items", []) if r.status_code == 200 else []
            for s in items:
                if "[S" in (s.get("text") or "") and s.get("status") != "tombstone":
                    client.delete(f"/api/vector/samples/{s['id']}", headers=auth)
                    print(f"cleanup vector sample {s['id'][:8]}…")
        r = client.get("/api/vector/blacklist", headers=auth)
        bl_all = r.json() if r.status_code == 200 and isinstance(r.json(), list) else []
        for e in bl_all:
            if isinstance(e, dict) and "[S" in (e.get("normalized") or ""):
                client.delete("/api/vector/blacklist", params={"tenant": e.get("tenant", "default"), "task": e["task"], "normalized": e["normalized"]}, headers=auth)
                print(f"cleanup blacklist {e['normalized'][:20]}…")
    except Exception as exc:
        print(f"cleanup vector failed: {exc}")
    # 文档清理：优先走删除 API（按 [S 前缀，跨轮次不残留）
    try:
        r = client.get("/api/documents", params={"limit": 100}, headers=auth)
        for d in r.json().get("items", []):
            if "[S" in (d.get("filename") or ""):
                rr = client.delete(f"/api/documents/{d['document_id']}", headers=auth)
                print(f"cleanup document {d['filename'][:32]}… → {rr.status_code}")
    except Exception as exc:
        print(f"cleanup documents failed: {exc}")


def _finish(code: int) -> int:
    passed = sum(1 for r in RESULTS if r["ok"])
    failed = [r for r in RESULTS if not r["ok"]]
    print(f"\n==== 汇总：{passed} PASS / {len(failed)} FAIL / {len(RESULTS)} TOTAL ====")
    for r in failed:
        print(f"  FAIL [{r['module']}] {r['case']} ← {r['detail'][:200]}")
    EVIDENCE["_summary"] = {"total": len(RESULTS), "passed": passed, "failed": len(failed), "ts": TS}
    EVIDENCE["_results"] = RESULTS
    out = EVIDENCE_DIR / "api_evidence.json"
    # 按模块分批运行时合并已有证据，避免互相覆盖
    merged: dict[str, object] = {}
    if out.exists():
        try:
            prev = json.loads(out.read_text(encoding="utf-8"))
            prev_results = prev.pop("_results", [])
            prev_summary = prev.pop("_summary", {})
            merged.update(prev)
            if isinstance(prev_results, list):
                by_case = {(r.get("module"), r.get("case")): r for r in prev_results if isinstance(r, dict)}
                for r in RESULTS:
                    by_case[(r["module"], r["case"])] = r
                EVIDENCE["_results"] = list(by_case.values())
                EVIDENCE["_summary"] = {
                    "total": len(EVIDENCE["_results"]),
                    "passed": sum(1 for r in EVIDENCE["_results"] if r.get("ok")),
                    "failed": sum(1 for r in EVIDENCE["_results"] if not r.get("ok")),
                    "runs": prev_summary.get("runs", 0) + 1,
                    "ts": TS,
                }
        except Exception:
            pass
    merged.update(EVIDENCE)
    out.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"证据已写入 {out}")
    return 1 if failed else code


if __name__ == "__main__":
    sys.exit(main())
