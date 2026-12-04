"""FastAPI 应用入口：配置、日志、数据库、路由、任务运行时生命周期。"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request

from app import __version__
from app.api.errors import register_exception_handlers
from app.api.routes import (
    agent_configs as agent_configs_route,
    api_keys as api_keys_route,
    agents,
    artifacts as artifacts_route,
    auth,
    chat,
    documents,
    gateway as gateway_route,
    knowledge,
    model_calls as model_calls_route,
    model_registry,
    models,
    monitor as monitor_route,
    prompts as prompts_route,
    providers,
    public_router as public_router_route,
    public_runs as public_runs_route,
    public_v1 as public_v1_route,
    router as router_route,
    router_evaluation as router_evaluation_route,
    schedules as schedules_route,
    settings as settings_route,
    system,
    tasks,
    vector_admin,
    workflow_runs as workflow_runs_route,
    workflows,
    webhooks as webhooks_route,
)
from app.config import get_config
from app.db import repo
from app.db.session import dispose_engine
from app.domain.agents import AgentDeps, create_registry
from app.domain.runtime import Scheduler, TaskQueue, Worker
from app.infra.checkpoint_store import DbCheckpointStore
from app.infra.document_store import DbDocumentStore
from app.infra.embedding import EmbeddingService
from app.infra.event_emitter import DbEventEmitter
from app.infra.model_gateway import ModelGateway
from app.infra.process_lock import ProcessLock, ProcessLockError
from app.infra.router_service import RouterService
from app.infra.search import SearxNGProvider
from app.infra.vector_index import create_index
from app.infra.vector_layer import VectorLayer
from app.infra.vector_store import VectorStore
from app.logging_conf import setup_logging
from app.runtime_settings import get_runtime_settings
from app.services.chat import ChatService
from app.services.knowledge import KnowledgeService
from app.services.orchestrator import Orchestrator
from app.services.schedule import ScheduleService
from app.services.task import TaskService
from app.services.webhooks import WebhookDispatcher

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """启动/关闭钩子：装配运行时组件，优雅关闭。"""
    cfg = get_config()
    system.mark_started()
    # 同一数据目录只允许一个后台调度/恢复循环；测试可显式关闭。
    process_lock: ProcessLock | None = None
    if cfg.get_bool("runtime.single_instance_lock", True):
        database_path = cfg.database_url.removeprefix("sqlite:///")
        if database_path and not database_path.startswith(":memory:") and "://" not in database_path:
            lock_path = Path(database_path).expanduser().resolve().parent / "auraflow.lock"
        else:
            lock_path = Path(cfg.get("runtime.lock_file") or "data/auraflow.lock")
        process_lock = ProcessLock(Path(cfg.get("runtime.lock_file") or lock_path))
        process_lock.acquire()
    if not cfg.is_secret_configured:
        logger.warning(
            "secrets_not_configured",
            extra={"event": "secrets_not_configured", "error_type": "missing_secret"},
        )

    registry = create_registry()
    # 先加载运行时配置，保证网关装配前模型选择已就绪
    await get_runtime_settings().load()
    gateway = ModelGateway.from_config()
    search_service = SearxNGProvider()
    embedding_service = EmbeddingService(gateway)
    vector_layer = await _build_vector_layer(cfg, embedding_service)
    router_service = RouterService(gateway, vector_layer=vector_layer)
    emitter = DbEventEmitter()
    checkpoints = DbCheckpointStore()
    document_store = DbDocumentStore()
    deps = AgentDeps(
        model_gateway=gateway,
        router_service=router_service,
        search_service=search_service,
        embedding_service=embedding_service,
        event_emitter=emitter,
        checkpoint_store=checkpoints,
        document_store=document_store,
    )
    queue = TaskQueue()
    worker = Worker(queue, registry, deps, emitter, checkpoint_store=checkpoints, cfg=cfg)
    scheduler = Scheduler(queue)
    task_service = TaskService(
        queue=queue,
        scheduler=scheduler,
        registry=registry,
        worker=worker,
        checkpoint_store=checkpoints,
    )
    # P9：ChatService 注入 task_service，对话消息先建 Task/Run 记录再直调
    chat_service = ChatService(
        gateway=gateway,
        search_service=search_service,
        embedding_service=embedding_service,
        emitter=emitter,
        checkpoint_store=checkpoints,
        registry=registry,
        router_service=router_service,
        task_service=task_service,
    )
    knowledge_service = KnowledgeService(embedding_service)
    orchestrator = Orchestrator(task_service)
    schedule_service = ScheduleService(task_service, scheduler, orchestrator)
    webhook_dispatcher = WebhookDispatcher()

    app.state.webhook_dispatcher = webhook_dispatcher
    app.state.registry = registry
    app.state.orchestrator = orchestrator
    app.state.schedule_service = schedule_service
    app.state.event_emitter = emitter
    app.state.chat_service = chat_service
    app.state.task_service = task_service
    app.state.knowledge_service = knowledge_service
    app.state.router_service = router_service
    app.state.vector_layer = vector_layer
    app.state.worker = worker
    app.state.queue = queue
    app.state.model_gateway = gateway

    await scheduler.start()
    # P1：从 DB 加载启用的周期调度计划（APScheduler 只负责触发）
    try:
        await schedule_service.load_active()
    except Exception as exc:
        logger.warning(
            "schedules_load_failed",
            extra={"event": "schedules_load_failed"},
            exc_info=exc,
        )
    # 队列恢复必须有结果：否则 DB 里的 queued 任务将永久无人消费
    for attempt in range(1, 4):
        try:
            await worker.recover()
            break
        except Exception as exc:  # 数据库未迁移时不影响 Web 层启动
            logger.error(
                "worker_recover_failed",
                extra={
                    "event": "worker_recover_failed",
                    "error_type": type(exc).__name__,
                    "attempt": attempt,
                },
                exc_info=exc,
            )
            if attempt < 3:
                await asyncio.sleep(2)
    # P1：恢复 DB 中的单次定时任务（未到期重新注册 job，已到期立即入队）
    try:
        await task_service.restore_scheduled()
    except Exception as exc:  # 表未迁移时不影响 Web 层启动
        logger.warning(
            "scheduled_tasks_restore_failed",
            extra={"event": "scheduled_tasks_restore_failed"},
            exc_info=exc,
        )
    # P9：上次进程遗留的 running 编排链自动续链——租约过期的链从第一个未完成步重建协程续链，
    # 与 Worker 接管过期 Task 对称；续不起来的兜底标记为 failed。
    try:
        result = await orchestrator.recover_stale_runs()
        if result["recovered"] or result["failed"]:
            logger.info(
                "orchestrator_stale_runs_recovered",
                extra={"event": "orchestrator_stale_runs_recovered", **result},
            )
    except Exception as exc:  # 表不存在时（未迁移）不影响启动
        logger.warning(
            "orchestrator_recover_failed",
            extra={"event": "orchestrator_recover_failed"},
            exc_info=exc,
        )
    await worker.start()
    await webhook_dispatcher.start()

    # 队列看门狗：周期性把 DB 中 queued 但缺失于内存队列的任务补入队列，
    # 防止「DB 排队中、队列为空、永不执行」的静默丢失。
    async def _queue_watchdog() -> None:
        while True:
            await asyncio.sleep(30)
            try:
                await worker.requeue_orphans()
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "queue_watchdog_failed",
                    extra={"event": "queue_watchdog_failed", "error_type": type(exc).__name__},
                    exc_info=exc,
                )

    watchdog_task = asyncio.create_task(_queue_watchdog())

    logger.info("app_started", extra={"event": "app_started", "backend": "local"})
    try:
        yield
    finally:
        watchdog_task.cancel()
        await webhook_dispatcher.stop()
        await scheduler.shutdown()
        await worker.stop()
        await chat_service.aclose()
        await dispose_engine()
        if process_lock is not None:
            process_lock.release()
        logger.info("app_stopped", extra={"event": "app_stopped"})


_TEST_LABEL_DESCRIPTIONS = {
    "chat": "日常闲聊，无需检索或工具",
    "translate": "翻译文本，保留语义",
    "rewrite": "润色或改写表达",
    "summarize": "压缩长文为要点",
    "math": "数学计算或公式推导",
    "logic": "逻辑推理与论证",
    "code": "编写、解释或调试代码",
    "search": "需要联网检索最新信息",
}


def _ensure_task(store: Any, task: str, tenant: str) -> None:
    """注册内置 task；已存在则保留人工配置。"""
    if store.get_task(task) is not None:
        return
    from app.schemas.router import IntentLabel

    store.upsert_task(
        task,
        tenant=tenant,
        label_set=[label.value for label in IntentLabel],
        label_descriptions=_TEST_LABEL_DESCRIPTIONS,
    )
    logger.info(
        "vector_task_seeded",
        extra={"event": "vector_task_seeded", "task": task, "tenant": tenant},
    )


def _ensure_test_task(store: Any, cfg: Any) -> None:
    """确保内置测试租户与通用对话租户存在；已存在则保留人工配置，不覆盖。"""
    test_task = cfg.get("vector.test_task", "router_test") or "router_test"
    _ensure_task(store, test_task, cfg.get("vector.test_tenant", "test") or "test")
    default_task = cfg.get("vector.default_task", "general_chat") or "general_chat"
    _ensure_task(store, default_task, "default")


async def _build_vector_layer(cfg: Any, embedding_service: EmbeddingService) -> VectorLayer | None:
    """装配向量层；任一步失败返回 None，RouterService 自动退回 d1router 原链路。"""
    try:
        store = VectorStore(Path(cfg.get("vector.data_dir") or "data/vector"), cfg)
        store.load()
        _ensure_test_task(store, cfg)
        dim = cfg.get_int("vector.dim", 768)
        backend = cfg.get("vector.backend") or "numpy"
        try:
            index = create_index(
                backend,
                dim,
                m=cfg.get_int("vector.hnsw.m", 16),
                ef=cfg.get_int("vector.hnsw.ef", 100),
                ef_construction=cfg.get_int("vector.hnsw.ef_construction", 200),
            )
        except ValueError as exc:
            logger.warning(
                "vector_backend_fallback",
                extra={
                    "event": "vector_backend_fallback",
                    "backend": backend,
                    "error_type": type(exc).__name__,
                },
            )
            index = create_index("numpy", dim)
        layer = VectorLayer(embedding_service, store, index, cfg)
        await layer.ensure_index()
        return layer
    except Exception as exc:  # noqa: BLE001 - 向量层不可用时静默降级
        logger.warning(
            "vector_layer_disabled",
            extra={"event": "vector_layer_disabled", "error_type": type(exc).__name__},
            exc_info=exc,
        )
        return None


def create_app() -> FastAPI:
    """构造 FastAPI 应用。"""
    cfg = get_config()
    setup_logging(cfg.log_level, cfg.log_format)

    app = FastAPI(title="AuraFlow", version=__version__, lifespan=lifespan)

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        """注入 request_id 与契约版本响应头（docs/04-接口/API.md §2.1、§2.3）。"""
        request_id = uuid.uuid4().hex
        request.state.request_id = request_id
        response = await call_next(request)
        response.headers["X-Request-Id"] = request_id
        if request.url.path.startswith("/v1/"):
            response.headers["X-AuraFlow-Request-Id"] = request_id
        response.headers["X-Api-Version"] = "1"
        return response

    register_exception_handlers(app)
    app.include_router(system.router)
    app.include_router(auth.router)
    app.include_router(agents.router)
    app.include_router(chat.router)
    app.include_router(tasks.router)
    app.include_router(artifacts_route.router)
    app.include_router(schedules_route.router)
    app.include_router(documents.router)
    app.include_router(knowledge.router)
    app.include_router(providers.router)
    app.include_router(model_registry.router)
    app.include_router(models.router)
    app.include_router(router_route.router)
    app.include_router(router_evaluation_route.router)
    app.include_router(settings_route.router)
    app.include_router(vector_admin.router)
    # P7 新增
    app.include_router(gateway_route.router)
    app.include_router(model_calls_route.router)
    app.include_router(monitor_route.router)
    app.include_router(agent_configs_route.router)
    app.include_router(prompts_route.router)
    app.include_router(public_v1_route.router)
    app.include_router(public_runs_route.router)
    app.include_router(public_router_route.router)
    app.include_router(api_keys_route.router)
    app.include_router(webhooks_route.router)
    # P8 新增
    app.include_router(workflows.router)
    app.include_router(workflow_runs_route.router)
    return app


app = create_app()
