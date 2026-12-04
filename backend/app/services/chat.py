"""对话编排服务（docs/02-架构/总体架构.md §4.1、§4.2）。

职责：会话/消息落库、幂等、后台执行 general_chat Agent、事件发射。

P9 改动：对话消息在直调 run_stream 之前先通过 TaskService 建一条
interactive tier 的 Task/Run 记录，让 Lane 并发仲裁、model_call 日志、
任务列表审计能统一看到这条对话；流式输出仍保持原有 message scope
SSE 能力——Worker 只暴露 run() 不暴露 run_stream()，对话不能完全
接管到 Worker 执行。这使得对话从「绕过 TaskQueue 的裸协程」变成
「有调度记录的交互式任务」，同时保留流式能力。
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from typing import Any

from app.config import get_config
from app.db import repo
from app.db.repo import json_dumps
from app.domain.agents import AgentDeps, AgentRegistry, RunContext, create_registry
from app.domain.agents.general_chat import PLACEHOLDER
from app.infra.checkpoint_store import DbCheckpointStore
from app.infra.embedding import EmbeddingService
from app.infra.event_emitter import DbEventEmitter
from app.infra.model_gateway import ModelGateway
from app.infra.ollama_client import ModelTimeoutError
from app.infra.search import SearxNGProvider
from app.runtime_settings import get_runtime_settings
from app.schemas.task import TaskCreateRequest

logger = logging.getLogger(__name__)

_TITLE_MAX_CHARS = 24


def _auto_title(content: str) -> str:
    """用首条消息生成会话标题（压缩空白并截断）。"""
    text = " ".join(content.split())
    if not text:
        return "新对话"
    return text if len(text) <= _TITLE_MAX_CHARS else f"{text[:_TITLE_MAX_CHARS]}…"


class ChatService:
    """通用对话应用服务。"""

    def __init__(
        self,
        *,
        gateway: ModelGateway | None = None,
        search_service: Any = None,
        embedding_service: Any = None,
        emitter: DbEventEmitter | None = None,
        checkpoint_store: DbCheckpointStore | None = None,
        registry: AgentRegistry | None = None,
        router_service: Any = None,
        task_service: Any = None,
    ) -> None:
        self.gateway = gateway or ModelGateway.from_config()
        self.search_service = (
            search_service if search_service is not None else SearxNGProvider()
        )
        self.embedding_service = embedding_service or EmbeddingService(self.gateway)
        self.emitter = emitter or DbEventEmitter()
        self.checkpoints = checkpoint_store or DbCheckpointStore()
        self.registry = registry or create_registry()
        # P9：注入 TaskService，让对话消息能先建任务记录再直调
        self.task_service = task_service
        self._deps = AgentDeps(
            model_gateway=self.gateway,
            router_service=router_service,
            search_service=self.search_service,
            embedding_service=self.embedding_service,
            event_emitter=self.emitter,
            checkpoint_store=self.checkpoints,
        )
        self._tasks: dict[str, asyncio.Task] = {}
        # P9：message_id → task_id 映射，便于取消/清理
        self._message_task: dict[str, str] = {}
        self._idempotency: dict[str, tuple[str, str]] = {}

    # ---- 会话 ----

    async def create_session(self, title: str) -> dict[str, Any]:
        session = await repo.create_chat_session(title or "新对话")
        return {
            "id": session.id,
            "title": session.title,
            "message_count": session.message_count,
            "created_at": session.created_at,
        }

    async def delete_session(self, session_id: str) -> None:
        """删除会话：先停掉在途任务（含 Task/Run），再清空消息与事件记录。"""
        from app.api.errors import ApiError

        if await repo.get_chat_session(session_id) is None:
            raise ApiError("not_found", message="会话不存在")

        messages = await repo.list_chat_messages(session_id)
        active_message_ids = [
            message.id
            for message in messages
            if message.id in self._tasks and not self._tasks[message.id].done()
        ]
        # P9：先通过 TaskService 取消对应的 Task/Run，让任务列表与 Lane 记录一致
        if self.task_service is not None:
            for message_id in active_message_ids:
                task_id = self._message_task.get(message_id)
                if task_id is not None:
                    try:
                        await self.task_service.cancel(task_id)
                    except ApiError:
                        # Task 已终态或不存在，忽略
                        pass
        # 再 cancel 本地直调协程
        coros = [self._tasks[message_id] for message_id in active_message_ids]
        for t in coros:
            t.cancel()
        if coros:
            await asyncio.gather(*coros, return_exceptions=True)

        deleted_ids = {message.id for message in messages}
        self._idempotency = {
            key: value for key, value in self._idempotency.items() if value[1] not in deleted_ids
        }
        for mid in deleted_ids:
            self._message_task.pop(mid, None)
        await repo.delete_chat_session(session_id)

    async def submit_message(
        self,
        session_id: str,
        content: str,
        search_mode: str,
        request_id: str,
        *,
        idempotency_key: str | None = None,
    ) -> tuple[dict[str, Any], bool]:
        """创建用户/助手消息、Task/Run 并异步执行；返回 (提交结果, 是否新建)。

        P9：对话消息先通过 TaskService 建一条 interactive tier 的 Task/Run，
        然后 ChatService 直接持有租约直调 run_stream——让 Lane 并发仲裁、
        model_call 日志、任务列表审计能统一看到这条对话；流式能力保留在
        message scope。Worker 只在租约过期且无 checkpoint 时才会接管，
        避免 ChatService 与 Worker 同时执行 general_chat 产生竞态。
        """
        session = await repo.get_chat_session(session_id)
        if session is None:
            from app.api.errors import ApiError

            raise ApiError("not_found", message="会话不存在")

        body_hash = hashlib.sha256(
            f"{session_id}:{content}:{search_mode}".encode("utf-8")
        ).hexdigest()
        if idempotency_key:
            cached = self._idempotency.get(idempotency_key)
            if cached is not None:
                cached_hash, message_id = cached
                if cached_hash != body_hash:
                    from app.api.errors import ApiError

                    raise ApiError("idempotency_conflict")
                return (
                    {
                        "message_id": message_id,
                        "session_id": session_id,
                        "status": "streaming",
                        "search_mode": search_mode,
                    },
                    False,
                )

        if session.message_count == 0:
            await repo.rename_chat_session(session_id, _auto_title(content))

        user_message = await repo.create_chat_message(
            session_id=session_id,
            role="user",
            content=content,
            request_id=request_id,
            status="completed",
            search_mode=search_mode,
        )
        # 记录原始提问，便于调试页回溯用户输入
        await self.emitter.emit(
            "message", user_message.id, "user_input", {"content": content}
        )
        assistant = await repo.create_chat_message(
            session_id=session_id,
            role="assistant",
            content="",
            request_id=request_id,
            status="streaming",
            search_mode="none",
        )
        await repo.bump_chat_session(session_id, 2)

        if idempotency_key:
            self._idempotency[idempotency_key] = (body_hash, assistant.id)

        # P9：先建 Task/Run 记录（interactive tier，不入队由 ChatService 自己持有租约）
        task_id: str | None = None
        run_id: str | None = None
        if self.task_service is not None:
            try:
                summary, _ = await self.task_service.create(
                    TaskCreateRequest(
                        agent_id="general_chat",
                        input={
                            "content": content,
                            "search_mode": search_mode,
                            "message_id": assistant.id,
                            "request_id": request_id,
                            "session_id": session_id,
                        },
                        tier="interactive",
                        timeout_s=600,
                    ),
                    source="chat",
                )
                task_id = summary["task_id"]
                # ChatService 直调 run_stream 不走 Worker，手动把租约持到自己手里
                from app.config import get_config as _get_cfg

                cfg = _get_cfg()
                chat_worker_id = f"chat:{assistant.id}"
                lease_s = cfg.get_float("task.lease.duration_s", 120.0)
                if await repo.claim_task(task_id, chat_worker_id, lease_s):
                    # claim 成功后 Task 已被置 running；手动建 Run 并置租约
                    task = await repo.get_task(task_id)
                    if task is not None and task.status == "running":
                        run = await repo.latest_run(task_id)
                        if run is None:
                            run = await repo.create_run(
                                task_id=task.id,
                                agent_id=task.agent_id,
                                agent_version="inline",
                                model_profile=None,
                                input_data={},
                                timeout_s=task.timeout_s,
                                lease_owner=chat_worker_id,
                                lease_expires_at=repo.utc_after(lease_s),
                            )
                            await repo.update_run(
                                run.id, status="running", started_at=repo.utc_after(0)
                            )
                            run_id = run.id
                        else:
                            await repo.update_run(
                                run.id,
                                status="running",
                                lease_owner=chat_worker_id,
                                lease_expires_at=repo.utc_after(lease_s),
                                started_at=repo.utc_after(0),
                            )
                            run_id = run.id
                    # 从内存队列摘除，避免 Worker 重复执行
                    await self.task_service.queue.remove(task_id)
                    await self.emitter.emit(
                        "run", run_id or "", "run_started",
                        {"run_id": run_id, "task_id": task_id, "source": "chat_inline"},
                    )
                self._message_task[assistant.id] = task_id
            except Exception:  # noqa: BLE001 - Task 记录失败不阻塞对话执行
                logger.warning("chat_task_create_failed", extra={"event": "chat_task_create_failed"})
                task_id = None

        task = asyncio.create_task(
            self._run_message(
                assistant.id, content, search_mode, request_id,
                task_id=task_id, run_id=run_id,
            )
        )
        self._tasks[assistant.id] = task
        task.add_done_callback(lambda _t: self._tasks.pop(assistant.id, None))

        return (
            {
                "message_id": assistant.id,
                "session_id": session_id,
                "status": "streaming",
                "search_mode": search_mode,
            },
            True,
        )

    async def cancel_message(self, message_id: str) -> None:
        task = self._tasks.get(message_id)
        # P9：先通过 TaskService 取消对应的 Task/Run，让任务列表一致
        if self.task_service is not None:
            task_id = self._message_task.get(message_id)
            if task_id is not None:
                from app.api.errors import ApiError

                try:
                    await self.task_service.cancel(task_id)
                except ApiError:
                    # Task 已终态或不存在，忽略
                    pass
        if task is not None and not task.done():
            task.cancel()
        await repo.update_chat_message(message_id, status="cancelled")

    # ---- 后台执行 ----

    async def _run_message(
        self,
        message_id: str,
        content: str,
        search_mode: str,
        request_id: str,
        *,
        task_id: str | None = None,
        run_id: str | None = None,
    ) -> None:
        from app.infra.gateway.context import (
            CallContext, CallSource, Priority,
            set_current_context, clear_current_context,
        )

        # P9：CallContext 里带上 task_id/run_id，让 Lane 并发仲裁与 model_call 日志统一
        ctx = CallContext(
            call_id=task_id or message_id,
            source=CallSource.CHAT,
            priority=Priority.REALTIME,
            task_id=task_id,
            run_id=run_id,
            message_id=message_id,
            request_id=request_id,
        )
        token = set_current_context(ctx)

        cfg = get_config()
        run_ctx = RunContext(
            run_id or message_id,
            task_id or "",
            cfg.get_int("task.default_timeout_s", 600),
            self.emitter,
            self.checkpoints,
            scope="message",
            scope_id=message_id,
        )
        # P9：定期续租约，避免 Worker 把 ChatService 直调的 Task 当成孤儿接管
        lease_heartbeat: asyncio.Task[Any] | None = None
        if task_id and run_id:
            lease_worker_id = f"chat:{message_id}"
            lease_seconds = cfg.get_float("task.lease.duration_s", 120.0)

            async def _lease_loop() -> None:
                while True:
                    await asyncio.sleep(cfg.get_float("task.lease.heartbeat_s", 20.0))
                    await repo.heartbeat_task(task_id, lease_worker_id, lease_seconds)
                    await repo.heartbeat_run(run_id, lease_worker_id, lease_seconds)

            lease_heartbeat = asyncio.create_task(_lease_loop())

        parts: list[str] = []
        citations: list[dict] = []
        resolved_mode = "none"

        try:
            agent = self.registry.instantiate("general_chat", self._deps)
            payload = await agent.validate_input(
                {"content": content, "search_mode": search_mode}
            )
            async for event in agent.run_stream(payload, run_ctx):
                event_type = event["event_type"]
                body = event.get("payload") or {}
                await self.emitter.emit("message", message_id, event_type, body)

                if event_type == "message_delta":
                    delta = str(body.get("delta", ""))
                    # 占位文案仅用于前端提示，不写入最终正文
                    if delta and delta != PLACEHOLDER:
                        parts.append(delta)
                elif event_type == "run_completed":
                    result = body.get("result") or {}
                    if result.get("text"):
                        parts = [str(result["text"])]
                    citations = body.get("citations") or []
                    resolved_mode = str(body.get("search_mode", "none"))

            await repo.update_chat_message(
                message_id,
                content="".join(parts),
                status="completed",
                citations=citations,
                search_mode=resolved_mode,
                model=get_runtime_settings().model.chat.primary,
            )
            # P9：补写 Task/Run 终态与 output_json（ChatService 直调 run_stream，Worker 不写）
            self._finalize_task_run(task_id, run_id, "completed",
                                    output={"text": "".join(parts), "citations": citations,
                                            "search_mode": resolved_mode},
                                    lease_heartbeat=lease_heartbeat)
        except asyncio.CancelledError:
            await repo.update_chat_message(
                message_id,
                content="".join(parts),
                status="cancelled",
            )
            await self.emitter.emit(
                "message",
                message_id,
                "run_completed",
                {"run_id": run_id or message_id, "status": "cancelled",
                 "result": {"text": "".join(parts)}},
            )
            self._finalize_task_run(task_id, run_id, "cancelled",
                                    lease_heartbeat=lease_heartbeat)
        except ModelTimeoutError as exc:
            logger.warning(
                "chat_message_timeout",
                extra={
                    "event": "chat_message_timeout",
                    "error_type": type(exc).__name__,
                    "request_id": request_id,
                },
            )
            await repo.update_chat_message(
                message_id,
                content="".join(parts),
                status="failed",
            )
            await self.emitter.emit(
                "message",
                message_id,
                "error",
                {"code": "model_timeout", "message": "模型生成超时，请重试"},
            )
            self._finalize_task_run(task_id, run_id, "failed",
                                    error_type="timeout",
                                    lease_heartbeat=lease_heartbeat)
        except Exception as exc:
            logger.error(
                "chat_message_failed",
                extra={
                    "event": "chat_message_failed",
                    "error_type": type(exc).__name__,
                    "request_id": request_id,
                },
                exc_info=exc,
            )
            await repo.update_chat_message(
                message_id,
                content="".join(parts),
                status="failed",
            )
            await self.emitter.emit(
                "message",
                message_id,
                "error",
                {"code": "internal_error", "message": "生成回复失败"},
            )
            self._finalize_task_run(task_id, run_id, "failed",
                                    error_type="internal",
                                    lease_heartbeat=lease_heartbeat)
        finally:
            set_current_context(None)
            if lease_heartbeat is not None and not lease_heartbeat.done():
                lease_heartbeat.cancel()

    def _finalize_task_run(
        self,
        task_id: str | None,
        run_id: str | None,
        status: str,
        *,
        output: dict[str, Any] | None = None,
        error_type: str | None = None,
        lease_heartbeat: asyncio.Task[Any] | None = None,
    ) -> None:
        """ChatService 直调 run_stream 后补写 Task/Run 终态（Worker 不感知）。

        用 create_task 异步提交，避免在 exception handler 里直接 await 导致
        CancelledError 被二次 cancel 吃掉。
        """
        if not task_id or not run_id:
            return
        # lease_heartbeat 可能还在跑，先取消
        if lease_heartbeat is not None and not lease_heartbeat.done():
            lease_heartbeat.cancel()

        async def _do() -> None:
            try:
                lease_worker_id = "chat:finalize"
                finished = repo.utc_after(0)
                # 先写 Run
                fields: dict[str, Any] = dict(
                    status="succeeded" if status == "completed" else status,
                    finished_at=finished,
                    lease_owner=None,
                    lease_expires_at=None,
                    heartbeat_at=None,
                    cancel_requested=status == "cancelled",
                )
                if output is not None:
                    fields["output_json"] = json_dumps(output)
                if error_type is not None:
                    fields["error_type"] = error_type
                await repo.update_run(run_id, **fields)
                # 再写 Task
                await repo.update_task(
                    task_id,
                    status="completed" if status == "completed" else status,
                    finished_at=finished,
                    cancel_requested=status == "cancelled",
                    lease_owner=None,
                    lease_expires_at=None,
                    heartbeat_at=None,
                    last_error=error_type,
                )
            except Exception:  # noqa: BLE001
                # 终态写失败不阻塞对话结果
                logger.warning("chat_finalize_task_failed",
                               extra={"event": "chat_finalize_task_failed",
                                      "task_id": task_id, "run_id": run_id},
                               exc_info=True)

        asyncio.create_task(_do())

    async def aclose(self) -> None:
        for task in list(self._tasks.values()):
            task.cancel()
        self._message_task.clear()
        if self.search_service is not None and hasattr(self.search_service, "aclose"):
            await self.search_service.aclose()
        if hasattr(self.gateway, "aclose"):
            await self.gateway.aclose()
