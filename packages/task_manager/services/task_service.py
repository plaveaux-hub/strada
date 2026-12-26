"""
task_service.py — BackgroundTask CRUD service.

All functions take a Session and return data. No HTTP concerns.
Thread-safe token increment uses a single UPDATE statement (no read-modify-write).
"""
from core.timeutil import utcnow

import json
import logging

from sqlalchemy.orm import Session
from sqlalchemy import text

from packages.task_manager.models.task_models import (
    BackgroundTask,
    STATUS_PENDING, STATUS_RUNNING, STATUS_COMPLETED, STATUS_FAILED, STATUS_CANCELLED,
    ACTIVE_STATUSES, TASK_TYPES,
)

logger = logging.getLogger("strada.task_manager")


# ── Create ────────────────────────────────────────────────────────────────────

def create_task(
    db: Session,
    *,
    task_type: str,
    payload: dict,
    project_id: int | None = None,
    launched_by: int | None = None,
    run_ref_id: int | None = None,
    run_ref_type: str | None = None,
    total_docs: int = 0,
) -> BackgroundTask:
    """
    Create a new BackgroundTask in pending state.
    Call this BEFORE launching the background thread.
    """
    if task_type not in TASK_TYPES:
        raise ValueError(f"Unknown task_type: {task_type!r}")

    progress = {"docs_done": [], "total_docs": total_docs}

    task = BackgroundTask(
        task_type    = task_type,
        status       = STATUS_PENDING,
        project_id   = project_id,
        launched_by  = launched_by,
        launched_at  = utcnow(),
        updated_at   = utcnow(),
        payload      = json.dumps(payload, default=str),
        progress     = json.dumps(progress),
        run_ref_id   = run_ref_id,
        run_ref_type = run_ref_type,
    )
    db.add(task)
    db.flush()  # get task.id before committing
    logger.info("Task #%d created — %s project=%s", task.id, task_type, project_id)
    return task


# ── Status transitions ────────────────────────────────────────────────────────

def mark_running(db: Session, task_id: int) -> None:
    db.execute(
        text("UPDATE background_tasks SET status=:s, updated_at=:ts WHERE id=:id"),
        {"s": STATUS_RUNNING, "ts": utcnow(), "id": task_id},
    )
    db.commit()


def mark_completed(db: Session, task_id: int) -> None:
    from packages.task_manager.services.thread_registry import unregister as _unreg
    _unreg(task_id)
    now = utcnow()
    db.execute(
        text("UPDATE background_tasks SET status=:s, updated_at=:ts, completed_at=:ts WHERE id=:id"),
        {"s": STATUS_COMPLETED, "ts": now, "id": task_id},
    )
    db.commit()


def mark_failed(db: Session, task_id: int, error_msg: str = "") -> None:
    from packages.task_manager.services.thread_registry import unregister as _unreg
    _unreg(task_id)
    now = utcnow()
    db.execute(
        text("""UPDATE background_tasks
                SET status=:s, updated_at=:ts, completed_at=:ts, error_msg=:err
                WHERE id=:id"""),
        {"s": STATUS_FAILED, "ts": now, "err": error_msg[:1000], "id": task_id},
    )
    db.commit()


def mark_cancelled(db: Session, task_id: int) -> None:
    now = utcnow()
    db.execute(
        text("UPDATE background_tasks SET status=:s, updated_at=:ts, completed_at=:ts WHERE id=:id"),
        {"s": STATUS_CANCELLED, "ts": now, "id": task_id},
    )
    db.commit()


# ── Progress update ───────────────────────────────────────────────────────────

def update_progress(
    db: Session,
    task_id: int,
    *,
    doc_id_done: int | None = None,
    extra: dict | None = None,
) -> None:
    """
    Record a completed document. Called once per document processed.
    Uses read-modify-write on progress JSON (task_id is unique per thread).
    """
    task = db.query(BackgroundTask).filter(BackgroundTask.id == task_id).first()
    if not task:
        return
    p = task.get_progress()
    if doc_id_done is not None:
        done = p.get("docs_done", [])
        if doc_id_done not in done:
            done.append(doc_id_done)
        p["docs_done"] = done
    if extra:
        p.update(extra)
    db.execute(
        text("UPDATE background_tasks SET progress=:p, updated_at=:ts WHERE id=:id"),
        {"p": json.dumps(p), "ts": utcnow(), "id": task_id},
    )
    db.commit()


# ── Token increment ───────────────────────────────────────────────────────────

def add_tokens(db: Session, task_id: int, tokens: int) -> None:
    """
    Atomically increment api_tokens_used by `tokens`.
    Single UPDATE — no read-modify-write race condition.
    Called after every Anthropic API call within a task.
    """
    if tokens <= 0:
        return
    db.execute(
        text("""UPDATE background_tasks
                SET api_tokens_used = api_tokens_used + :t,
                    updated_at = :ts
                WHERE id = :id"""),
        {"t": tokens, "ts": utcnow(), "id": task_id},
    )
    # Note: caller commits when appropriate (typically per-passage or per-document)


# ── Kill ──────────────────────────────────────────────────────────────────────

def request_kill(db: Session, task_id: int) -> bool:
    """
    Request cancellation of a running task.
    Sets status=cancelled — the background thread checks this on each iteration
    and stops gracefully.
    Returns True if the task was in an active state and was cancelled.
    """
    task = db.query(BackgroundTask).filter(BackgroundTask.id == task_id).first()
    if not task:
        return False
    if task.status not in ACTIVE_STATUSES:
        return False
    mark_cancelled(db, task_id)
    logger.info("Task #%d kill requested", task_id)
    return True


def is_cancelled(db: Session, task_id: int) -> bool:
    """
    Lightweight check for the background thread's cancellation loop.
    Uses a raw SQL query to avoid session cache returning stale state.
    """
    row = db.execute(
        text("SELECT status FROM background_tasks WHERE id=:id"),
        {"id": task_id},
    ).fetchone()
    return row is not None and row[0] == STATUS_CANCELLED


# ── Query ─────────────────────────────────────────────────────────────────────

def list_tasks(
    db: Session,
    *,
    active_only: bool = False,
    project_id: int | None = None,
    limit: int = 100,
) -> list[BackgroundTask]:
    """List tasks, most recent first."""
    q = db.query(BackgroundTask)
    if active_only:
        q = q.filter(BackgroundTask.status.in_(ACTIVE_STATUSES))
    if project_id is not None:
        q = q.filter(BackgroundTask.project_id == project_id)
    return q.order_by(BackgroundTask.launched_at.desc()).limit(limit).all()


def get_task(db: Session, task_id: int) -> BackgroundTask | None:
    return db.query(BackgroundTask).filter(BackgroundTask.id == task_id).first()


def get_pending_for_resume(db: Session) -> list[BackgroundTask]:
    """
    Return tasks that need to be resumed after a server restart.
    Tasks that were 'running' at shutdown are reset to 'pending' here.
    """
    # First reset any orphaned 'running' tasks to 'pending'
    db.execute(
        text("""UPDATE background_tasks
                SET status=:pending, updated_at=:ts
                WHERE status=:running"""),
        {"pending": STATUS_PENDING, "running": STATUS_RUNNING, "ts": utcnow()},
    )
    db.commit()

    return (
        db.query(BackgroundTask)
        .filter(BackgroundTask.status == STATUS_PENDING)
        .order_by(BackgroundTask.launched_at.asc())
        .all()
    )

def cleanup_old_tasks(db: Session, *, days: int = 30) -> int:
    """
    Delete completed/failed/cancelled BackgroundTask records older than `days`.
    Called at server startup to prevent unbounded table growth (P2-TASK-TTL).
    Returns the number of rows deleted.
    """
    from datetime import timedelta
    from packages.task_manager.models.task_models import BackgroundTask

    cutoff = utcnow() - timedelta(days=days)
    deleted = (
        db.query(BackgroundTask)
        .filter(
            BackgroundTask.status.in_(["completed", "failed", "cancelled"]),
            BackgroundTask.launched_at < cutoff,
        )
        .delete(synchronize_session=False)
    )
    db.commit()
    return deleted
