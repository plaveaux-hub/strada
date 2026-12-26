"""
tasks_v1.py — Background task management API.

GET  /api/v1/admin/tasks          — list tasks (admin only)
GET  /api/v1/admin/tasks/{id}     — task detail
POST /api/v1/admin/tasks/{id}/kill — request cancellation
"""
from core.timeutil import utcnow

import logging
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from core.database import get_db
from core.auth import get_current_user
from packages.task_manager.services.task_service import list_tasks, get_task

logger = logging.getLogger("strada.task_manager")
router = APIRouter(prefix="/api/v1/admin", tags=["tasks"])


def _require_admin(request: Request, db: Session):
    user = get_current_user(request, db)
    if not user:
        return None, JSONResponse({"ok": False, "error": "Not authenticated"}, status_code=401)
    if user.role != "admin":
        return None, JSONResponse({"ok": False, "error": "Forbidden — admin only"}, status_code=403)
    return user, None


@router.get("/tasks", response_class=JSONResponse)
def list_all_tasks(
    request: Request,
    active_only: bool = False,
    db: Session = Depends(get_db),
):
    """List background tasks. Admin only."""
    user, err = _require_admin(request, db)
    if err:
        return err
    tasks = list_tasks(db, active_only=active_only, limit=200)

    # Enrich with project name and launcher username
    project_names: dict[int, str] = {}
    user_names:    dict[int, str] = {}

    from core.models import Project, User
    for task in tasks:
        if task.project_id and task.project_id not in project_names:
            proj = db.query(Project).filter(Project.id == task.project_id).first()
            project_names[task.project_id] = proj.name if proj else f"#{task.project_id}"
        if task.launched_by and task.launched_by not in user_names:
            u = db.query(User).filter(User.id == task.launched_by).first()
            user_names[task.launched_by] = u.username if u else f"user#{task.launched_by}"

    result = []
    for task in tasks:
        d = task.to_dict()
        d["project_name"] = project_names.get(task.project_id, "—") if task.project_id else "Admin"
        d["launched_by_name"] = user_names.get(task.launched_by, "—") if task.launched_by else "System"
        result.append(d)

    return JSONResponse({"ok": True, "tasks": result, "total": len(result)})


@router.get("/tasks/{task_id}", response_class=JSONResponse)
def get_task_detail(task_id: int, request: Request, db: Session = Depends(get_db)):
    user, err = _require_admin(request, db)
    if err:
        return err
    task = get_task(db, task_id)
    if not task:
        return JSONResponse({"ok": False, "error": "Task not found"}, status_code=404)
    return JSONResponse({"ok": True, "task": task.to_dict(include_payload=False)})


@router.post("/tasks/{task_id}/kill", response_class=JSONResponse)
def kill_task(task_id: int, request: Request, db: Session = Depends(get_db)):
    """
    Immediately kill the worker process for a task.

    Uses OS-level SIGKILL (Linux) / TerminateProcess (Windows).
    The child process is terminated instantly — even if blocked waiting
    for an LLM response. Sockets, memory, and connections are released by the OS.
    """
    user, err = _require_admin(request, db)
    if err:
        return err

    from sqlalchemy import text as _text
    from packages.task_manager.models.task_models import ACTIVE_STATUSES

    row = db.execute(
        _text("SELECT id, status FROM background_tasks WHERE id=:id"),
        {"id": task_id},
    ).fetchone()

    if not row:
        return JSONResponse({"ok": False, "error": "Task not found"}, status_code=404)

    _, current_status = row
    if current_status not in ACTIVE_STATUSES:
        return JSONResponse(
            {"ok": False, "error": f"Task is already {current_status}"},
            status_code=409,
        )

    # ── Kill the child process immediately (OS-level) ─────────────────────────
    from packages.task_manager.services.process_registry import kill as _kill_proc
    proc_killed = _kill_proc(task_id)

    # ── Mark cancelled in DB ──────────────────────────────────────────────────
    db.execute(
        _text("""UPDATE background_tasks
                 SET status='cancelled', updated_at=:ts, completed_at=:ts,
                     worker_pid=NULL
                 WHERE id=:id"""),
        {"ts": utcnow(), "id": task_id},
    )
    db.commit()

    logger.info(
        "Task #%d killed by %s (proc_killed=%s)",
        task_id, user.username, proc_killed,
    )
    return JSONResponse({
        "ok":         True,
        "task_id":    task_id,
        "proc_killed": proc_killed,
        "message":    f"Task #{task_id} killed",
    })


def _may_see_task(db, user, task) -> bool:
    """A task is visible to a STRADA admin, to whoever launched it, and to members of its project."""
    if getattr(user, "role", None) == "admin" or task.launched_by == user.id:
        return True
    if task.project_id is None:
        return False
    from core.auth import get_project_role
    return get_project_role(db, user, task.project_id) is not None


@router.get("/tasks/{task_id}/poll", response_class=JSONResponse)
def poll_task(task_id: int, request: Request, db: Session = Depends(get_db)):
    """
    Poll a task for status and results.
    Called by the frontend every 2s while a task is running.
    Returns DB state — no in-memory store consulted.
    """
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"ok": False, "error": "Not authenticated"}, status_code=401)

    task = get_task(db, task_id)
    if not task or not _may_see_task(db, user, task):
        # Same answer for "absent" and "not yours": task ids are sequential.
        return JSONResponse({"ok": False, "error": "Task not found"}, status_code=404)

    progress = task.get_progress()
    return JSONResponse({
        "ok":          True,
        "task_id":     task.id,
        "task_type":   task.task_type,
        "status":      task.status,
        "progress_pct": task.progress_pct,
        "elapsed_s":   task.elapsed_seconds,
        "error_msg":   task.error_msg or "",
        # Matrix-batch / llm_call results
        "results":     progress.get("results", []),
        "processed":   progress.get("processed", 0),
        "total":       progress.get("total", 0),
        "errors":      progress.get("errors", 0),
        "inner_scored": progress.get("inner_scored", 0),
        "inner_total":  progress.get("inner_total", 0),
        "status_detail": progress.get("status_detail", ""),
    })
