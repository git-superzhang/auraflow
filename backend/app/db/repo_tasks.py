"""Task/Run/Step/Workflow/WorkflowRun/Schedule 仓储函数。

从 repo.py 拆出，保持函数签名和行为完全一致。
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import Select, case, delete, exists, func, select, text, update

from app.db.base import utc_after, utcnow_iso
from app.db.models import (
    AgentConfig,
    Artifact,
    BatchItem,
    Checkpoint,
    EventRecord,
    Run,
    Schedule,
    Step,
    Task,
    Workflow,
    WorkflowRun,
    WorkflowStep,
    WorkflowStepRun,
)
from app.db.repo_api import add_outbox_event
from app.db.repo_utils import json_dumps, json_loads, new_id
from app.db.session import get_session_factory

# ---- Task / Run / Step ----


async def create_task(
    *,
    idempotency_key: str,
    task_type: str,
    agent_id: str,
    input_data: dict[str, Any],
    tier: str = "background",
    status: str = "queued",
    priority: int = 0,
    scheduled_at: str | None = None,
    timeout_s: int = 600,
    workflow_id: str | None = None,
    step_seq: int | None = None,
    model_overrides: dict[str, Any] | None = None,
    source: str | None = None,
    schedule_id: str | None = None,
    agent_config_id: str | None = None,
    available_at: str | None = None,
    max_attempts: int = 4,
    idempotency_scope: str = "default",
    request_hash: str | None = None,
    api_key_id: str | None = None,
    prompt_id: str | None = None,
    prompt_version: int | None = None,
) -> Task:
    row = Task(
        id=new_id(),
        idempotency_key=idempotency_key,
        type=task_type,
        tier=tier,
        status=status,
        agent_id=agent_id,
        input=json_dumps(input_data),
        priority=priority,
        scheduled_at=scheduled_at,
        timeout_s=timeout_s,
        workflow_id=workflow_id,
        step_seq=step_seq,
        model_overrides_json=json_dumps(model_overrides) if model_overrides else None,
        source=source,
        schedule_id=schedule_id,
        agent_config_id=agent_config_id,
        available_at=available_at or (scheduled_at if status == "scheduled" else utcnow_iso()),
        max_attempts=max_attempts,
        idempotency_scope=idempotency_scope,
        request_hash=request_hash,
        api_key_id=api_key_id,
        prompt_id=prompt_id,
        prompt_version=prompt_version,
        created_at=utcnow_iso(),
    )
    async with get_session_factory()() as session:
        session.add(row)
        await session.commit()
    return row


async def get_task(task_id: str) -> Task | None:
    async with get_session_factory()() as session:
        return await session.get(Task, task_id)


async def get_task_by_idempotency(key: str) -> Task | None:
    async with get_session_factory()() as session:
        result = await session.execute(select(Task).where(Task.idempotency_key == key))
        return result.scalar_one_or_none()


async def update_task(task_id: str, **fields: Any) -> None:
    async with get_session_factory()() as session:
        row = await session.get(Task, task_id)
        if row is None:
            return
        for key, value in fields.items():
            setattr(row, key, value)
        await session.commit()


async def activate_scheduled_task(task_id: str) -> bool:
    """把到期的 scheduled 任务原子切换为 queued；已被取消/已激活时返回 False。"""
    async with get_session_factory()() as session:
        result = await session.execute(
            update(Task)
            .where(
                Task.id == task_id,
                Task.status == "scheduled",
                Task.cancel_requested.is_(False),
                (Task.scheduled_at.is_(None)) | (Task.scheduled_at <= utcnow_iso()),
            )
            .values(
                status="queued",
                available_at=utcnow_iso(),
            )
        )
        await session.commit()
        return bool(result.rowcount)


async def requeue_terminal_task(task_id: str) -> bool:
    """批处理失败项重试：仅允许终态任务回到 queued，避免重复拉起运行中任务。"""
    async with get_session_factory()() as session:
        result = await session.execute(
            update(Task)
            .where(
                Task.id == task_id,
                Task.status.in_(("completed", "failed", "cancelled")),
            )
            .values(
                status="queued",
                finished_at=None,
                available_at=utcnow_iso(),
                cancel_requested=False,
            )
        )
        await session.commit()
        return bool(result.rowcount)


# ---- P2：任务租约队列 ----


async def cancel_queued_task(task_id: str) -> bool:
    """取消已写取消标志但尚未领取的 queued 任务，避免永久停留在 queued。"""
    async with get_session_factory()() as session:
        result = await session.execute(
            update(Task)
            .where(
                Task.id == task_id,
                Task.status.in_(("queued", "scheduled")),
                Task.cancel_requested.is_(True),
            )
            .values(
                status="cancelled",
                finished_at=utcnow_iso(),
                available_at=None,
                lease_owner=None,
                lease_expires_at=None,
                heartbeat_at=None,
            )
        )
        await session.commit()
        return bool(result.rowcount)


async def request_task_cancel(task_id: str) -> bool:
    """原子登记取消；queued/scheduled 直接终态，running 由租约持有者收尾。"""
    now = utcnow_iso()
    async with get_session_factory()() as session:
        result = await session.execute(
            update(Task)
            .where(Task.id == task_id, Task.status.in_(("queued", "scheduled")))
            .values(status="cancelled", cancel_requested=True, finished_at=now)
        )
        queued_changed = bool(result.rowcount)
        if not queued_changed:
            result = await session.execute(
                update(Task)
                .where(Task.id == task_id, Task.status == "running")
                .values(cancel_requested=True)
            )
        await session.commit()
        return queued_changed or bool(result.rowcount)


async def request_run_cancel(run_id: str) -> bool:
    """仅给活动 Run 登记取消；终态 Run 不受影响。"""
    async with get_session_factory()() as session:
        result = await session.execute(
            update(Run)
            .where(
                Run.id == run_id,
                Run.status.in_(("created", "running", "retrying", "waiting_io")),
            )
            .values(cancel_requested=True)
        )
        await session.commit()
        return bool(result.rowcount)


async def claim_task(task_id: str, worker_id: str, lease_seconds: float) -> bool:
    """原子领取：只有仍为 queued 且已到 available_at 的任务可被置为 running。"""
    now = utcnow_iso()
    deadline = utc_after(lease_seconds)
    async with get_session_factory()() as session:
        result = await session.execute(
            update(Task)
            .where(
                Task.id == task_id,
                Task.status == "queued",
                Task.cancel_requested.is_(False),
                (Task.available_at.is_(None)) | (Task.available_at <= now),
            )
            .values(
                status="running",
                lease_owner=worker_id,
                lease_expires_at=deadline,
                heartbeat_at=now,
                started_at=func.coalesce(Task.started_at, now),
                attempt=Task.attempt + 1,
            )
        )
        await session.commit()
        return bool(result.rowcount)


async def heartbeat_task(task_id: str, worker_id: str, lease_seconds: float) -> bool:
    now = utcnow_iso()
    async with get_session_factory()() as session:
        result = await session.execute(
            update(Task)
            .where(
                Task.id == task_id,
                Task.status == "running",
                Task.lease_owner == worker_id,
                Task.cancel_requested.is_(False),
            )
            .values(heartbeat_at=now, lease_expires_at=utc_after(lease_seconds))
        )
        await session.commit()
        return bool(result.rowcount)


async def heartbeat_run(run_id: str, worker_id: str, lease_seconds: float) -> bool:
    now = utcnow_iso()
    async with get_session_factory()() as session:
        result = await session.execute(
            update(Run)
            .where(
                Run.id == run_id,
                Run.status == "running",
                Run.lease_owner == worker_id,
                Run.cancel_requested.is_(False),
                exists().where(
                    Task.id == Run.task_id,
                    Task.status == "running",
                    Task.lease_owner == worker_id,
                    Task.cancel_requested.is_(False),
                ),
            )
            .values(heartbeat_at=now, lease_expires_at=utc_after(lease_seconds))
        )
        await session.commit()
        return bool(result.rowcount)


async def finish_task(
    task_id: str,
    worker_id: str,
    status: str,
    *,
    last_error: str | None = None,
) -> bool:
    """租约持有者终结任务；晚到完成不能覆盖取消或已接管状态。"""
    now = utcnow_iso()
    stmt = (
        update(Task)
        .where(
            Task.id == task_id,
            Task.status == "running",
            Task.lease_owner == worker_id,
        )
        .values(
            status=status,
            finished_at=now,
            lease_owner=None,
            lease_expires_at=None,
            heartbeat_at=None,
            last_error=last_error,
        )
    )
    if status != "cancelled":
        # 取消意图优先：执行者必须改走 cancelled 收尾，不能把取消写成成功/失败。
        stmt = stmt.where(Task.cancel_requested.is_(False))
    async with get_session_factory()() as session:
        result = await session.execute(stmt)
        await session.commit()
        return bool(result.rowcount)


async def finish_run(
    run_id: str,
    worker_id: str,
    status: str,
    *,
    error_type: str | None = None,
    output_json: str | None = None,
    retry_count: int | None = None,
) -> bool:
    """仅当前租约持有者可终结活动 Run，晚到写入不能复活/覆盖其他执行者。"""
    values: dict[str, Any] = {
        "status": status,
        "finished_at": utcnow_iso(),
        "lease_owner": None,
        "lease_expires_at": None,
        "heartbeat_at": None,
    }
    if error_type is not None:
        values["error_type"] = error_type
    if output_json is not None:
        values["output_json"] = output_json
    if retry_count is not None:
        values["retry_count"] = retry_count
    async with get_session_factory()() as session:
        result = await session.execute(
            update(Run)
            .where(
                Run.id == run_id,
                Run.status.in_(("created", "running", "retrying", "waiting_io")),
                Run.lease_owner == worker_id,
                exists().where(
                    Task.id == Run.task_id,
                    Task.status == "running",
                    Task.lease_owner == worker_id,
                ),
            )
            .values(**values)
        )
        await session.commit()
        return bool(result.rowcount)


async def finish_task_and_run(
    task_id: str,
    run_id: str,
    worker_id: str,
    status: str,
    *,
    error_type: str | None = None,
    output_json: str | None = None,
    retry_count: int | None = None,
) -> bool:
    """在同一事务中终结 Task 与 Run；任一方租约失效则两者都不更新。"""
    task_values: dict[str, Any] = {
        "status": status,
        "finished_at": utcnow_iso(),
        "lease_owner": None,
        "lease_expires_at": None,
        "heartbeat_at": None,
        "last_error": error_type,
    }
    task_stmt = (
        update(Task)
        .where(
            Task.id == task_id,
            Task.status == "running",
            Task.lease_owner == worker_id,
        )
        .values(**task_values)
    )
    if status != "cancelled":
        task_stmt = task_stmt.where(Task.cancel_requested.is_(False))

    run_status = "succeeded" if status == "completed" else status
    run_values: dict[str, Any] = {
        "status": run_status,
        "finished_at": utcnow_iso(),
        "lease_owner": None,
        "lease_expires_at": None,
        "heartbeat_at": None,
        "error_type": error_type,
    }
    if output_json is not None:
        run_values["output_json"] = output_json
    if retry_count is not None:
        run_values["retry_count"] = retry_count

    async with get_session_factory()() as session:
        task_result = await session.execute(task_stmt)
        if not task_result.rowcount:
            await session.rollback()
            return False
        run_result = await session.execute(
            update(Run)
            .where(
                Run.id == run_id,
                Run.task_id == task_id,
                Run.status.in_(("created", "running", "retrying", "waiting_io")),
                Run.lease_owner == worker_id,
            )
            .values(**run_values)
        )
        if not run_result.rowcount:
            await session.rollback()
            return False
        task_row = await session.get(Task, task_id)
        await add_outbox_event(
            session,
            event_type=f"run.{run_status if run_status != 'succeeded' else 'completed'}",
            resource_type="run",
            resource_id=run_id,
            api_key_id=getattr(task_row, "api_key_id", None),
            payload={
                "run_id": run_id,
                "task_id": task_id,
                "status": run_status,
                "output": json_loads(output_json, None) if output_json else None,
                "error": error_type,
                "finished_at": run_values["finished_at"],
            },
        )
        await session.commit()
        return True


async def requeue_task(task_id: str, worker_id: str, delay_seconds: float = 0.0) -> bool:
    """把租约持有者的运行中任务放回 queued，等待下次到期领取。"""
    async with get_session_factory()() as session:
        result = await session.execute(
            update(Task)
            .where(
                Task.id == task_id,
                Task.status == "running",
                Task.lease_owner == worker_id,
            )
            .values(
                status="queued",
                available_at=utc_after(max(delay_seconds, 0.0)),
                lease_owner=None,
                lease_expires_at=None,
                heartbeat_at=None,
                finished_at=None,
            )
        )
        await session.commit()
        return bool(result.rowcount)


async def schedule_retry_task(
    task_id: str, worker_id: str, delay_seconds: float, last_error: str
) -> bool:
    """失败后退避：任务回到 queued，available_at 控制下次可见时间。"""
    async with get_session_factory()() as session:
        result = await session.execute(
            update(Task)
            .where(
                Task.id == task_id,
                Task.status == "running",
                Task.lease_owner == worker_id,
            )
            .values(
                status="queued",
                available_at=utc_after(max(delay_seconds, 0.0)),
                lease_owner=None,
                lease_expires_at=None,
                heartbeat_at=None,
                last_error=last_error,
                finished_at=None,
            )
        )
        await session.commit()
        return bool(result.rowcount)


async def list_expired_running_tasks(limit: int = 100) -> list[Task]:
    now = utcnow_iso()
    async with get_session_factory()() as session:
        result = await session.execute(
            select(Task)
            .where(
                Task.status == "running",
                (Task.lease_expires_at.is_(None)) | (Task.lease_expires_at < now),
            )
            .limit(limit)
        )
        return list(result.scalars())


async def list_due_queued_tasks(limit: int = 100) -> list[Task]:
    now = utcnow_iso()
    async with get_session_factory()() as session:
        result = await session.execute(
            select(Task)
            .where(
                Task.status == "queued",
                (Task.available_at.is_(None)) | (Task.available_at <= now),
            )
            .order_by(Task.created_at.asc())
            .limit(limit)
        )
        return list(result.scalars())


async def takeover_expired_task(task_id: str, stale_owner: str | None) -> bool:
    """接管到期租约：仅当任务仍为 running 且租约已过期时回到 queued。"""
    now = utcnow_iso()
    stmt = (
        update(Task)
        .where(
            Task.id == task_id,
            Task.status == "running",
            (Task.lease_expires_at.is_(None)) | (Task.lease_expires_at < now),
            Task.lease_owner == stale_owner,
        )
        .values(
            status=case((Task.cancel_requested.is_(True), "cancelled"), else_="queued"),
            available_at=case((Task.cancel_requested.is_(True), None), else_=now),
            finished_at=case((Task.cancel_requested.is_(True), now), else_=None),
            lease_owner=None,
            lease_expires_at=None,
            heartbeat_at=None,
        )
    )
    async with get_session_factory()() as session:
        result = await session.execute(stmt)
        await session.commit()
        return bool(result.rowcount)


async def reset_run_for_takeover(run_id: str, *, cancelled: bool = False) -> None:
    """有安全恢复点时重置旧 Run；取消场景直接落 cancelled。"""
    now = utcnow_iso()
    async with get_session_factory()() as session:
        await session.execute(
            update(Run)
            .where(Run.id == run_id)
            .values(
                status="cancelled" if cancelled else "created",
                lease_owner=None,
                lease_expires_at=None,
                heartbeat_at=None,
                cancel_requested=cancelled,
                finished_at=now if cancelled else None,
            )
        )
        await session.commit()


async def mark_task_lease_expired(
    task_id: str,
    error_type: str = "lease_expired",
    stale_owner: str | None = None,
    *,
    require_expired: bool = False,
) -> bool:
    """无安全恢复点：仅终结指定租约的当前执行者，避免误伤新租约。"""
    now = utcnow_iso()
    async with get_session_factory()() as session:
        conditions = [Task.id == task_id, Task.status == "running"]
        if stale_owner is not None:
            conditions.append(Task.lease_owner == stale_owner)
        if require_expired:
            conditions.append(
                (Task.lease_expires_at.is_(None)) | (Task.lease_expires_at < now)
            )
        result = await session.execute(
            update(Task)
            .where(*conditions)
            .values(
                status=case((Task.cancel_requested.is_(True), "cancelled"), else_="failed"),
                finished_at=now,
                last_error=case(
                    (Task.cancel_requested.is_(True), None), else_=error_type
                ),
                lease_owner=None,
                lease_expires_at=None,
                heartbeat_at=None,
            )
        )
        if not result.rowcount:
            await session.rollback()
            return False
        await session.execute(
            update(Run)
            .where(Run.task_id == task_id, Run.status == "running")
            .values(
                status=case((Run.cancel_requested.is_(True), "cancelled"), else_="failed"),
                error_type=case(
                    (Run.cancel_requested.is_(True), None), else_=error_type
                ),
                finished_at=now,
                lease_owner=None,
                lease_expires_at=None,
                heartbeat_at=None,
            )
        )
        await session.commit()
        return True


async def release_task_lease(task_id: str, worker_id: str) -> None:
    async with get_session_factory()() as session:
        await session.execute(
            update(Task)
            .where(Task.id == task_id, Task.lease_owner == worker_id)
            .values(lease_owner=None, lease_expires_at=None, heartbeat_at=None)
        )
        await session.commit()


# ---- Artifact / BatchItem（P1 产物与批处理闭环） ----


async def list_artifacts_for_task(task_id: str) -> list[dict[str, Any]]:
    """返回某任务全部 Run 的产物元数据（按创建时间升序）。"""
    async with get_session_factory()() as session:
        rows = (
            await session.execute(
                select(
                    Artifact.id,
                    Artifact.run_id,
                    Artifact.kind,
                    Artifact.content_hash,
                    Artifact.storage_path,
                    Artifact.meta,
                    Artifact.created_at,
                )
                .join(Run, Run.id == Artifact.run_id)
                .where(Run.task_id == task_id)
                .order_by(Artifact.created_at.asc())
            )
        ).all()
    return [
        {
            "artifact_id": r[0],
            "run_id": r[1],
            "kind": r[2],
            "content_hash": r[3],
            "storage_path": r[4],
            "meta": json_loads(r[5], {}),
            "created_at": r[6],
        }
        for r in rows
    ]


async def get_artifact(artifact_id: str) -> dict[str, Any] | None:
    async with get_session_factory()() as session:
        row = (
            await session.execute(
                select(
                    Artifact.id,
                    Artifact.run_id,
                    Artifact.kind,
                    Artifact.content_hash,
                    Artifact.storage_path,
                    Artifact.meta,
                    Artifact.created_at,
                ).where(Artifact.id == artifact_id)
            )
        ).first()
    if row is None:
        return None
    return {
        "artifact_id": row[0],
        "run_id": row[1],
        "kind": row[2],
        "content_hash": row[3],
        "storage_path": row[4],
        "meta": json_loads(row[5], {}),
        "created_at": row[6],
    }


async def list_batch_items(
    task_id: str,
    *,
    status: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], int]:
    stmt = select(BatchItem).where(BatchItem.task_id == task_id)
    count_stmt = select(func.count()).select_from(BatchItem).where(BatchItem.task_id == task_id)
    if status:
        stmt = stmt.where(BatchItem.status == status)
        count_stmt = count_stmt.where(BatchItem.status == status)
    stmt = stmt.order_by(BatchItem.created_at.asc()).limit(limit).offset(offset)
    async with get_session_factory()() as session:
        rows = list((await session.execute(stmt)).scalars())
        total = int((await session.execute(count_stmt)).scalar_one())
    return (
        [
            {
                "id": row.id,
                "item_key": row.item_key,
                "status": row.status,
                "output_json": row.output_json,
                "error": row.error,
                "retry_count": row.retry_count,
                "created_at": row.created_at,
                "updated_at": row.updated_at,
            }
            for row in rows
        ],
        total,
    )


async def batch_item_summary(task_id: str) -> dict[str, int]:
    async with get_session_factory()() as session:
        rows = (
            await session.execute(
                select(BatchItem.status, func.count())
                .where(BatchItem.task_id == task_id)
                .group_by(BatchItem.status)
            )
        ).all()
    summary = {"pending": 0, "done": 0, "failed": 0, "skipped": 0}
    for status, count in rows:
        if status in summary:
            summary[status] = int(count)
    summary["total"] = sum(summary.values())
    return summary


async def reset_batch_items(task_id: str, item_key: str | None = None) -> int:
    """把 failed 批次条目标记为 pending；返回重置条数。"""
    stmt = update(BatchItem).where(
        BatchItem.task_id == task_id, BatchItem.status == "failed"
    )
    if item_key is not None:
        stmt = stmt.where(BatchItem.item_key == item_key)
    async with get_session_factory()() as session:
        result = await session.execute(stmt.values(status="pending", error=""))
        await session.commit()
        return int(result.rowcount or 0)


async def delete_task(task_id: str) -> dict[str, Any]:
    """删除任务及其全部关联数据。

    级联清理：runs → steps / checkpoints / artifacts / run 事件，batch_items，
    最后删除 tasks 行；编排历史 workflow_runs.steps_json 与 schedules.last_task_id
    中对本任务的引用置空。返回被删除的 run 列表与产物文件路径，供调用方清理磁盘文件。
    """
    async with get_session_factory()() as session:
        task = await session.get(Task, task_id)
        if task is None:
            return {"run_ids": [], "artifact_paths": []}
        workflow_id = task.workflow_id

        run_ids = list(
            (await session.execute(select(Run.id).where(Run.task_id == task_id))).scalars()
        )
        artifact_paths: list[str] = []
        if run_ids:
            artifact_rows = await session.execute(
                select(Artifact.storage_path).where(Artifact.run_id.in_(run_ids))
            )
            artifact_paths = [row[0] for row in artifact_rows]
            await session.execute(
                delete(EventRecord).where(
                    EventRecord.scope == "run", EventRecord.scope_id.in_(run_ids)
                )
            )
            await session.execute(delete(Artifact).where(Artifact.run_id.in_(run_ids)))
            await session.execute(delete(Checkpoint).where(Checkpoint.run_id.in_(run_ids)))
            await session.execute(delete(Step).where(Step.run_id.in_(run_ids)))
            await session.execute(delete(Run).where(Run.id.in_(run_ids)))
        await session.execute(delete(BatchItem).where(BatchItem.task_id == task_id))
        # 持久化时间表中的“最近任务”引用一并置空
        await session.execute(
            update(Schedule)
            .where(Schedule.last_task_id == task_id)
            .values(last_task_id=None)
        )
        await session.delete(task)

        # 编排历史里的步骤仍保留，但不再指向已删除的任务
        if workflow_id:
            wf_runs = list(
                (
                    await session.execute(
                        select(WorkflowRun).where(WorkflowRun.workflow_id == workflow_id)
                    )
                ).scalars()
            )
            for wf_run in wf_runs:
                steps = json_loads(wf_run.steps_json, [])
                changed = False
                if isinstance(steps, list):
                    for step in steps:
                        if isinstance(step, dict) and step.get("task_id") == task_id:
                            step["task_id"] = None
                            changed = True
                if changed:
                    wf_run.steps_json = json_dumps(steps)
        await session.commit()
    return {"run_ids": run_ids, "artifact_paths": artifact_paths}


async def list_tasks(
    *,
    status: str | None = None,
    agent_id: str | None = None,
    tier: str | None = None,
    schedule_id: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> tuple[list[Task], int]:
    stmt: Select = select(Task)
    count_stmt = select(func.count()).select_from(Task)
    for column, value in (
        (Task.status, status),
        (Task.agent_id, agent_id),
        (Task.tier, tier),
    ):
        if value:
            stmt = stmt.where(column == value)
            count_stmt = count_stmt.where(column == value)
    if schedule_id:
        # "__manual__" 是前端约定的特殊值：筛选没有绑定任何周期计划的手动/一次性任务
        if schedule_id == "__manual__":
            stmt = stmt.where(Task.schedule_id.is_(None))
            count_stmt = count_stmt.where(Task.schedule_id.is_(None))
        else:
            stmt = stmt.where(Task.schedule_id == schedule_id)
            count_stmt = count_stmt.where(Task.schedule_id == schedule_id)
    stmt = stmt.order_by(Task.created_at.desc()).limit(limit).offset(offset)
    async with get_session_factory()() as session:
        rows = list((await session.execute(stmt)).scalars())
        total = int((await session.execute(count_stmt)).scalar_one())
    return rows, total


async def list_tasks_by_status(status: str) -> list[Task]:
    async with get_session_factory()() as session:
        result = await session.execute(select(Task).where(Task.status == status))
        return list(result.scalars())


async def create_run(
    *,
    task_id: str,
    agent_id: str,
    agent_version: str,
    model_profile: str | None,
    input_data: dict[str, Any],
    timeout_s: int,
    model_overrides: dict[str, Any] | None = None,
    lease_owner: str | None = None,
    lease_expires_at: str | None = None,
) -> Run:
    async with get_session_factory()() as session:
        result = await session.execute(
            select(func.max(Run.seq)).where(Run.task_id == task_id)
        )
        seq = int(result.scalar_one_or_none() or 0) + 1
        row = Run(
            id=new_id(),
            task_id=task_id,
            seq=seq,
            status="created",
            agent_id=agent_id,
            agent_version=agent_version,
            model_profile=model_profile,
            input=json_dumps(input_data),
            timeout_s=timeout_s,
            model_overrides_json=json_dumps(model_overrides) if model_overrides else None,
            lease_owner=lease_owner,
            lease_expires_at=lease_expires_at,
            heartbeat_at=utcnow_iso() if lease_owner else None,
        )
        session.add(row)
        await session.commit()
    return row


async def get_run(run_id: str) -> Run | None:
    async with get_session_factory()() as session:
        return await session.get(Run, run_id)


async def update_run(run_id: str, **fields: Any) -> None:
    async with get_session_factory()() as session:
        row = await session.get(Run, run_id)
        if row is None:
            return
        for key, value in fields.items():
            setattr(row, key, value)
        await session.commit()


async def list_runs_for_task(task_id: str) -> list[Run]:
    async with get_session_factory()() as session:
        result = await session.execute(
            select(Run).where(Run.task_id == task_id).order_by(Run.seq.asc())
        )
        return list(result.scalars())


async def latest_run(task_id: str) -> Run | None:
    async with get_session_factory()() as session:
        result = await session.execute(
            select(Run).where(Run.task_id == task_id).order_by(Run.seq.desc()).limit(1)
        )
        return result.scalar_one_or_none()


async def list_runs_by_status(status: str) -> list[Run]:
    async with get_session_factory()() as session:
        result = await session.execute(select(Run).where(Run.status == status))
        return list(result.scalars())


async def create_step(run_id: str, name: str, order: int) -> Step:
    row = Step(id=new_id(), run_id=run_id, name=name, order=order, status="pending")
    async with get_session_factory()() as session:
        session.add(row)
        await session.commit()
    return row


async def update_step(step_id: str, **fields: Any) -> None:
    async with get_session_factory()() as session:
        row = await session.get(Step, step_id)
        if row is None:
            return
        for key, value in fields.items():
            setattr(row, key, value)
        await session.commit()


async def list_steps(run_id: str) -> list[Step]:
    async with get_session_factory()() as session:
        result = await session.execute(
            select(Step).where(Step.run_id == run_id).order_by(Step.order.asc())
        )
        return list(result.scalars())


# ---- Checkpoint ----


async def save_checkpoint(run_id: str, step_name: str, data: dict[str, Any]) -> str:
    row = Checkpoint(
        id=new_id(),
        run_id=run_id,
        step_name=step_name,
        data=json_dumps(data),
        created_at=utcnow_iso(),
    )
    async with get_session_factory()() as session:
        session.add(row)
        await session.commit()
    return row.id


async def load_checkpoint(run_id: str) -> dict[str, Any] | None:
    async with get_session_factory()() as session:
        result = await session.execute(
            select(Checkpoint)
            .where(Checkpoint.run_id == run_id)
            .order_by(Checkpoint.created_at.desc(), text("rowid DESC"))
            .limit(1)
        )
        row = result.scalar_one_or_none()
    return json_loads(row.data, None) if row is not None else None


# ---- EventRecord ----

async def list_event_records(
    scope: str, scope_id: str, *, after_seq: int = 0
) -> list[EventRecord]:
    async with get_session_factory()() as session:
        result = await session.execute(
            select(EventRecord)
            .where(
                EventRecord.scope == scope,
                EventRecord.scope_id == scope_id,
                EventRecord.seq > after_seq,
            )
            .order_by(EventRecord.seq.asc())
        )
        return list(result.scalars())

# ---- P8：编排 workflows / workflow_steps ----


async def create_workflow(
    *,
    key: str,
    name: str,
    description: str = "",
    enabled: bool = True,
    on_failure: str = "stop",
    timeout_s: int = 1800,
) -> Workflow:
    now = utcnow_iso()
    row = Workflow(
        id=new_id(),
        key=key,
        name=name,
        description=description,
        enabled=enabled,
        on_failure=on_failure,
        timeout_s=timeout_s,
        created_at=now,
        updated_at=now,
    )
    async with get_session_factory()() as session:
        session.add(row)
        await session.commit()
    return row


async def get_workflow(workflow_id: str) -> Workflow | None:
    async with get_session_factory()() as session:
        return await session.get(Workflow, workflow_id)


async def get_workflow_by_key(key: str) -> Workflow | None:
    async with get_session_factory()() as session:
        result = await session.execute(select(Workflow).where(Workflow.key == key))
        return result.scalar_one_or_none()


async def list_workflows() -> list[Workflow]:
    async with get_session_factory()() as session:
        result = await session.execute(select(Workflow).order_by(Workflow.created_at.asc()))
        return list(result.scalars())


async def update_workflow(workflow_id: str, **fields: Any) -> None:
    fields.setdefault("updated_at", utcnow_iso())
    async with get_session_factory()() as session:
        row = await session.get(Workflow, workflow_id)
        if row is None:
            return
        for key, value in fields.items():
            setattr(row, key, value)
        await session.commit()


async def delete_workflow(workflow_id: str) -> None:
    async with get_session_factory()() as session:
        await session.execute(delete(WorkflowStep).where(WorkflowStep.workflow_id == workflow_id))
        await session.execute(delete(Workflow).where(Workflow.id == workflow_id))
        await session.commit()


async def replace_workflow_steps(workflow_id: str, steps: list[dict[str, Any]]) -> None:
    """全量替换步骤定义。

    steps 元素：step_type（agent/python）/ agent_id / code / config_id /
    condition / input_map / params / model_overrides / seq。
    python 步骤 agent_id 写空字符串（列 NOT NULL）。
    """
    async with get_session_factory()() as session:
        await session.execute(delete(WorkflowStep).where(WorkflowStep.workflow_id == workflow_id))
        for index, step in enumerate(steps):
            session.add(
                WorkflowStep(
                    id=new_id(),
                    workflow_id=workflow_id,
                    seq=int(step.get("seq", index)),
                    step_type=str(step.get("step_type") or "agent"),
                    agent_id=str(step.get("agent_id") or ""),
                    code=step.get("code") or None,
                    config_id=step.get("config_id") or None,
                    condition_json=json_dumps(step["condition"])
                    if step.get("condition")
                    else None,
                    input_map_json=json_dumps(step.get("input_map") or {}),
                    params_json=json_dumps(step.get("params") or {}),
                    model_overrides_json=json_dumps(step["model_overrides"])
                    if step.get("model_overrides")
                    else None,
                    created_at=utcnow_iso(),
                )
            )
        await session.commit()


async def list_workflow_steps(workflow_id: str) -> list[WorkflowStep]:
    async with get_session_factory()() as session:
        result = await session.execute(
            select(WorkflowStep)
            .where(WorkflowStep.workflow_id == workflow_id)
            .order_by(WorkflowStep.seq.asc())
        )
        return list(result.scalars())


async def list_tasks_by_workflow(workflow_id: str) -> list[Task]:
    async with get_session_factory()() as session:
        result = await session.execute(
            select(Task).where(Task.workflow_id == workflow_id).order_by(Task.created_at.asc())
        )
        return list(result.scalars())

async def get_agent_config(config_id: str) -> AgentConfig | None:
    async with get_session_factory()() as session:
        return await session.get(AgentConfig, config_id)


async def get_agent_config_by_key(key: str) -> AgentConfig | None:
    async with get_session_factory()() as session:
        result = await session.execute(
            select(AgentConfig).where(AgentConfig.key == key)
        )
        return result.scalar_one_or_none()

# ---- P1：Schedule 周期调度 ----


async def list_schedules() -> list[Schedule]:
    async with get_session_factory()() as session:
        result = await session.execute(select(Schedule).order_by(Schedule.created_at.desc()))
        return list(result.scalars())


async def get_schedule(schedule_id: str) -> Schedule | None:
    async with get_session_factory()() as session:
        return await session.get(Schedule, schedule_id)


async def create_schedule(**fields: Any) -> Schedule:
    row = Schedule(
        id=new_id(),
        agent_id=fields.get("agent_id"),
        workflow_id=fields.get("workflow_id"),
        config_key=fields.get("config_key"),
        cron=fields["cron"],
        window_start=fields.get("window_start"),
        window_end=fields.get("window_end"),
        timezone=fields.get("timezone", "Asia/Shanghai"),
        overlap_policy=fields.get("overlap_policy", "skip"),
        tier=fields.get("tier", "scheduled"),
        priority=fields.get("priority", 0),
        timeout_s=fields.get("timeout_s", 600),
        input_json=json_dumps(fields.get("input_data") or {}),
        status=fields.get("status", "active"),
        source=fields.get("source", "manual"),
        next_run_at=fields.get("next_run_at"),
        last_run_id=fields.get("last_run_id"),
        last_run_type=fields.get("last_run_type"),
        created_at=utcnow_iso(),
        updated_at=utcnow_iso(),
    )
    async with get_session_factory()() as session:
        session.add(row)
        await session.commit()
    return row


async def update_schedule(schedule_id: str, **fields: Any) -> None:
    async with get_session_factory()() as session:
        row = await session.get(Schedule, schedule_id)
        if row is None:
            return
        for key, value in fields.items():
            setattr(row, key, value)
        row.updated_at = utcnow_iso()
        await session.commit()


async def delete_schedule(schedule_id: str) -> bool:
    async with get_session_factory()() as session:
        row = await session.get(Schedule, schedule_id)
        if row is None:
            return False
        await session.delete(row)
        await session.commit()
        return True

# ---- P1：编排运行链（workflow_runs） ----


async def create_workflow_run(
    *,
    workflow_id: str,
    workflow_name: str,
    input_data: dict[str, Any],
    api_key_id: str | None = None,
    idempotency_key: str | None = None,
) -> WorkflowRun:
    row = WorkflowRun(
        id=new_id(),
        workflow_id=workflow_id,
        workflow_name=workflow_name,
        status="running",
        input_json=json_dumps(input_data),
        steps_json="[]",
        started_at=utcnow_iso(),
        api_key_id=api_key_id,
        idempotency_key=idempotency_key,
    )
    async with get_session_factory()() as session:
        session.add(row)
        await session.commit()
    return row


async def update_workflow_run(run_id: str, **fields: Any) -> None:
    async with get_session_factory()() as session:
        row = await session.get(WorkflowRun, run_id)
        if row is None:
            return
        for key, value in fields.items():
            setattr(row, key, value)
        await session.commit()


async def get_workflow_run(run_id: str) -> WorkflowRun | None:
    async with get_session_factory()() as session:
        return await session.get(WorkflowRun, run_id)


async def is_workflow_run_running(run_id: str) -> bool:
    """判断 WorkflowRun 是否仍在运行（用于 overlap skip 策略）。"""
    run = await get_workflow_run(run_id)
    return run is not None and run.status == "running"


async def get_workflow_run_by_public_key(api_key_id: str, idempotency_key: str) -> WorkflowRun | None:
    async with get_session_factory()() as session:
        result = await session.execute(
            select(WorkflowRun).where(
                WorkflowRun.api_key_id == api_key_id,
                WorkflowRun.idempotency_key == idempotency_key,
            )
        )
        return result.scalar_one_or_none()


async def claim_workflow_run(run_id: str, worker_id: str, lease_seconds: float) -> bool:
    now = utcnow_iso()
    async with get_session_factory()() as session:
        result = await session.execute(
            update(WorkflowRun)
            .where(
                WorkflowRun.id == run_id,
                WorkflowRun.status == "running",
                WorkflowRun.cancel_requested.is_(False),
            )
            .values(
                lease_owner=worker_id,
                lease_expires_at=utc_after(lease_seconds),
                heartbeat_at=now,
            )
        )
        await session.commit()
        return bool(result.rowcount)


async def heartbeat_workflow_run(
    run_id: str, worker_id: str, lease_seconds: float, step_seq: int | None = None
) -> bool:
    values: dict[str, Any] = {
        "heartbeat_at": utcnow_iso(),
        "lease_expires_at": utc_after(lease_seconds),
    }
    if step_seq is not None:
        values["current_step_seq"] = step_seq
    async with get_session_factory()() as session:
        result = await session.execute(
            update(WorkflowRun)
            .where(
                WorkflowRun.id == run_id,
                WorkflowRun.lease_owner == worker_id,
                WorkflowRun.status == "running",
                WorkflowRun.cancel_requested.is_(False),
            )
            .values(**values)
        )
        await session.commit()
        return bool(result.rowcount)


async def finish_workflow_run(
    run_id: str,
    worker_id: str,
    status: str,
    *,
    error: str | None = None,
) -> bool:
    """租约持有者终结 WorkflowRun，并在同一事务写 outbox。"""
    async with get_session_factory()() as session:
        result = await session.execute(
            update(WorkflowRun)
            .where(
                WorkflowRun.id == run_id,
                WorkflowRun.lease_owner == worker_id,
                WorkflowRun.status == "running",
            )
            .values(
                status=case(
                    (WorkflowRun.cancel_requested.is_(True), "cancelled"),
                    else_=status,
                ),
                error=case(
                    (WorkflowRun.cancel_requested.is_(True), "编排已取消"),
                    else_=error,
                ),
                finished_at=utcnow_iso(),
                lease_owner=None,
                lease_expires_at=None,
                heartbeat_at=None,
            )
        )
        if result.rowcount:
            row = await session.get(WorkflowRun, run_id)
            final_status = "cancelled" if row and row.cancel_requested else status
            await add_outbox_event(
                session,
                event_type=f"workflow.{final_status}",
                resource_type="workflow_run",
                resource_id=run_id,
                api_key_id=getattr(row, "api_key_id", None),
                payload={
                    "workflow_run_id": run_id,
                    "workflow_id": row.workflow_id if row else None,
                    "status": final_status,
                    "error": error,
                    "finished_at": utcnow_iso(),
                },
            )
        await session.commit()
        return bool(result.rowcount)


# ---- P2：WorkflowStepRun ----


async def create_step_run(
    workflow_run_id: str,
    seq: int,
    *,
    step_type: str,
    agent_id: str,
    task_id: str | None,
    status: str,
    input_data: dict[str, Any] | None = None,
) -> WorkflowStepRun:
    """创建或重试同一步骤；唯一键保证重启/重试不会出现重复 seq。"""
    async with get_session_factory()() as session:
        existing = await session.execute(
            select(WorkflowStepRun).where(
                WorkflowStepRun.workflow_run_id == workflow_run_id,
                WorkflowStepRun.seq == seq,
            )
        )
        row = existing.scalar_one_or_none()
        if row is not None:
            row.step_type = step_type
            row.agent_id = agent_id
            row.task_id = task_id
            row.status = status
            row.input_json = json_dumps(input_data or {})
            row.error = None
            row.output_json = None
            row.attempt = int(row.attempt or 0) + 1
            row.started_at = utcnow_iso() if status == "running" else None
            row.finished_at = None
            row.duration_ms = 0
        else:
            row = WorkflowStepRun(
                id=new_id(),
                workflow_run_id=workflow_run_id,
                seq=seq,
                step_type=step_type,
                agent_id=agent_id,
                task_id=task_id,
                status=status,
                input_json=json_dumps(input_data or {}),
                started_at=utcnow_iso() if status == "running" else None,
            )
            session.add(row)
        await session.commit()
    return row


async def update_step_run(workflow_run_id: str, seq: int, **fields: Any) -> bool:
    async with get_session_factory()() as session:
        result = await session.execute(
            update(WorkflowStepRun)
            .where(
                WorkflowStepRun.workflow_run_id == workflow_run_id,
                WorkflowStepRun.seq == seq,
            )
            .values(**fields)
        )
        await session.commit()
        return bool(result.rowcount)


async def list_step_runs(workflow_run_id: str) -> list[WorkflowStepRun]:
    async with get_session_factory()() as session:
        result = await session.execute(
            select(WorkflowStepRun)
            .where(WorkflowStepRun.workflow_run_id == workflow_run_id)
            .order_by(WorkflowStepRun.seq.asc())
        )
        return list(result.scalars())


async def fail_stale_workflow_runs_detailed() -> list[WorkflowRun]:
    """启动时标记遗留 running 链；返回被标记的行以便记录当前子任务。"""
    async with get_session_factory()() as session:
        result = await session.execute(
            select(WorkflowRun).where(WorkflowRun.status == "running")
        )
        rows = list(result.scalars())
        for row in rows:
            running_children: list[str] = []
            for step in json_loads(row.steps_json, []) or []:
                task_id = step.get("task_id") if isinstance(step, dict) else None
                if not task_id:
                    continue
                child = await session.get(Task, str(task_id))
                if child is not None and child.status in {"running", "queued", "scheduled"}:
                    running_children.append(f"{task_id}:{child.status}")
            row.status = "failed"
            row.error = "服务重启，编排链中断；已完成步骤输出已保留，可从失败步重试"
            if running_children:
                row.error += f"；仍在运行的子任务：{', '.join(running_children[:5])}"
            row.finished_at = utcnow_iso()
            row.lease_owner = None
            row.lease_expires_at = None
            row.heartbeat_at = None
        await session.commit()
        return rows


async def list_orphan_workflow_runs() -> list[WorkflowRun]:
    """查找租约已过期但 status 仍为 running 的编排链（供 Orchestrator 自动续链）。

    P9：与 Worker 接管过期 Task 对称——Orchestrator 接管过期编排链，
    复用 retry() 里那套「读 step_runs → 找第一个未完成步 → 重建 initial_context → 调 _start 续链」逻辑。
    """
    async with get_session_factory()() as session:
        result = await session.execute(
            select(WorkflowRun).where(
                WorkflowRun.status == "running",
                WorkflowRun.lease_expires_at.isnot(None),
                WorkflowRun.lease_expires_at < utcnow_iso(),
            )
        )
        return list(result.scalars())


async def mark_workflow_run_failed(run_id: str, error: str) -> bool:
    """兜底：Orchestrator 续链失败时手动把编排链标记为 failed，避免永久挂起。"""
    async with get_session_factory()() as session:
        result = await session.execute(
            update(WorkflowRun).where(
                WorkflowRun.id == run_id,
                WorkflowRun.status == "running",
            ).values(
                status="failed",
                error=error,
                finished_at=utcnow_iso(),
                lease_owner=None,
                lease_expires_at=None,
                heartbeat_at=None,
            )
        )
        await session.commit()
        return bool(result.rowcount)


async def list_workflow_runs(
    workflow_id: str | None = None,
    limit: int = 50,
    *,
    offset: int = 0,
    status: str | None = None,
) -> list[WorkflowRun]:
    stmt = select(WorkflowRun)
    if workflow_id:
        stmt = stmt.where(WorkflowRun.workflow_id == workflow_id)
    if status:
        stmt = stmt.where(WorkflowRun.status == status)
    stmt = (
        stmt.order_by(WorkflowRun.started_at.desc()).limit(limit).offset(offset)
    )
    async with get_session_factory()() as session:
        result = await session.execute(stmt)
        return list(result.scalars())


async def count_workflow_runs(
    workflow_id: str | None = None, status: str | None = None
) -> int:
    stmt = select(func.count()).select_from(WorkflowRun)
    if workflow_id:
        stmt = stmt.where(WorkflowRun.workflow_id == workflow_id)
    if status:
        stmt = stmt.where(WorkflowRun.status == status)
    async with get_session_factory()() as session:
        return int((await session.execute(stmt)).scalar_one())


async def fail_stale_workflow_runs() -> int:
    """启动时把上次进程遗留的 running 链标记为失败，避免永久挂起。"""
    async with get_session_factory()() as session:
        result = await session.execute(
            select(WorkflowRun).where(WorkflowRun.status == "running")
        )
        rows = list(result.scalars())
        for row in rows:
            running_children: list[str] = []
            for step in json_loads(row.steps_json, []) or []:
                task_id = step.get("task_id") if isinstance(step, dict) else None
                if not task_id:
                    continue
                child = await session.get(Task, str(task_id))
                if child is not None and child.status in {"running", "queued", "scheduled"}:
                    running_children.append(f"{task_id}:{child.status}")
            row.status = "failed"
            row.error = "服务重启，编排链中断；已完成步骤输出已保留，可从失败步重试"
            if running_children:
                row.error += f"；仍在运行的子任务：{', '.join(running_children[:5])}"
            row.finished_at = utcnow_iso()
            row.lease_owner = None
            row.lease_expires_at = None
            row.heartbeat_at = None
        if rows:
            await session.execute(
                update(WorkflowStepRun)
                .where(
                    WorkflowStepRun.workflow_run_id.in_([row.id for row in rows]),
                    WorkflowStepRun.status == "running",
                )
                .values(
                    status="failed",
                    error="服务重启，步骤执行中断",
                    finished_at=utcnow_iso(),
                )
            )
        await session.commit()
        return len(rows)
