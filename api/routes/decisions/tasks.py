from core.timeutil import utcnow
import logging
from typing import Optional

from fastapi import Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from core.auth import log_action
from core.database import get_db
from core.models import (
    ExecutionTask,
    EXECUTION_TASK_STATUSES,
    EXECUTION_TASK_PRIORITIES,
)

logger = logging.getLogger("strada.decisions")

from api.routes.decisions._shared import (
    router,
    _auth, _require_case, _can_write,
)

# ══════════════════════════════════════════════════════════════════════════════
# Module 4.2 — Execution Tracking
# ══════════════════════════════════════════════════════════════════════════════
#
# Endpoints:
#   GET    /{project_id}/decisions/{case_id}/tasks          list_tasks
#   POST   /{project_id}/decisions/{case_id}/tasks          create_task
#   GET    /{project_id}/decisions/{case_id}/tasks/{task_id} get_task
#   PATCH  /{project_id}/decisions/{case_id}/tasks/{task_id} update_task
#   DELETE /{project_id}/decisions/{case_id}/tasks/{task_id} delete_task
#   POST   /{project_id}/decisions/{case_id}/tasks/seed      seed_tasks_from_option
#   GET    /{project_id}/decisions/{case_id}/tasks/summary   tasks_summary


def _serialize_task(task: "ExecutionTask", user_map: dict = None) -> dict:
    user_map = user_map or {}
    return {
        "id":                     task.id,
        "case_id":                task.case_id,
        "option_id":              task.option_id,
        "option_lever_action_id": task.option_lever_action_id,
        "title":                  task.title,
        "description":            task.description,
        "lever_name":             task.lever_name,
        "priority":               task.priority,
        "assignee_id":            task.assignee_id,
        "assignee_name":          user_map.get(task.assignee_id),
        "due_date":               task.due_date.isoformat() if task.due_date else None,
        "started_at":             task.started_at.isoformat() if task.started_at else None,
        "completed_at":           task.completed_at.isoformat() if task.completed_at else None,
        "status":                 task.status,
        "completion_pct":         task.progress,
        "blockage_reason":        task.blockage_reason,
        "blockage_reported_at":   task.blockage_reported_at.isoformat() if task.blockage_reported_at else None,
        "drift_event_id":         task.drift_event_id,
        "completion_note":        task.completion_note,
        "is_overdue":             task.is_overdue,
        "created_at":             task.created_at.isoformat() if task.created_at else None,
        "updated_at":             task.updated_at.isoformat() if task.updated_at else None,
    }


def _task_user_map(db, tasks):
    """Resolve assignee display names for a list of tasks."""
    from core.models import User
    ids = {t.assignee_id for t in tasks if t.assignee_id}
    if not ids:
        return {}
    users = db.query(User).filter(User.id.in_(ids)).all()
    return {u.id: (u.display_name or u.username) for u in users}


@router.get("/{project_id}/decisions/{case_id}/tasks/summary")
def get_tasks_summary(
    request: Request,
    project_id: int,
    case_id: int,
    db: Session = Depends(get_db),
):
    """
    Return a compact progress summary for the Execution tab.

    Response:
      total, by_status {pending, in_progress, done, blocked, cancelled},
      by_lever [{lever_name, total, done, blocked}],
      overall_pct (0–100), overdue_count, has_blocker
    """
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    case = _require_case(db, project_id, case_id)
    if not case:
        return JSONResponse({"error": "Not found"}, status_code=404)

    tasks = db.query(ExecutionTask).filter(
        ExecutionTask.case_id == case_id
    ).all()

    if not tasks:
        return JSONResponse({
            "total": 0, "by_status": {}, "by_lever": [],
            "overall_pct": 0, "overdue_count": 0, "has_blocker": False,
        })

    by_status: dict = {}
    for t in tasks:
        by_status[t.status] = by_status.get(t.status, 0) + 1

    lever_agg: dict = {}
    for t in tasks:
        key = t.lever_name or "other"
        if key not in lever_agg:
            lever_agg[key] = {"lever_name": key, "total": 0, "done": 0, "blocked": 0}
        lever_agg[key]["total"] += 1
        if t.status == "done":
            lever_agg[key]["done"] += 1
        if t.status == "blocked":
            lever_agg[key]["blocked"] += 1

    done_count    = by_status.get("done", 0)
    active_total  = sum(1 for t in tasks if t.status != "cancelled")
    overall_pct   = int(done_count / active_total * 100) if active_total else 0
    overdue_count = sum(1 for t in tasks if t.is_overdue)
    has_blocker   = by_status.get("blocked", 0) > 0

    return JSONResponse({
        "total":        len(tasks),
        "by_status":    by_status,
        "by_lever":     sorted(lever_agg.values(), key=lambda x: x["lever_name"]),
        "overall_pct":  overall_pct,
        "overdue_count": overdue_count,
        "has_blocker":  has_blocker,
    })


@router.get("/{project_id}/decisions/{case_id}/tasks")
def list_tasks(
    request: Request,
    project_id: int,
    case_id: int,
    status: Optional[str] = None,
    lever_name: Optional[str] = None,
    db: Session = Depends(get_db),
):
    """
    List ExecutionTasks for a case.

    Query params (optional):
      status     — filter by task status
      lever_name — filter by lever (people/process/system/data/budget/roadmap)
    """
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    case = _require_case(db, project_id, case_id)
    if not case:
        return JSONResponse({"error": "Not found"}, status_code=404)

    q = db.query(ExecutionTask).filter(ExecutionTask.case_id == case_id)
    if status:
        q = q.filter(ExecutionTask.status == status)
    if lever_name:
        q = q.filter(ExecutionTask.lever_name == lever_name)
    tasks = q.order_by(
        ExecutionTask.lever_name,
        ExecutionTask.priority.desc(),
        ExecutionTask.due_date,
        ExecutionTask.id,
    ).all()

    umap = _task_user_map(db, tasks)
    return JSONResponse({
        "case_id": case_id,
        "total":   len(tasks),
        "items":   [_serialize_task(t, umap) for t in tasks],
    })


@router.post("/{project_id}/decisions/{case_id}/tasks")
async def create_task(
    request: Request,
    project_id: int,
    case_id: int,
    db: Session = Depends(get_db),
):
    """
    Create an ExecutionTask for a case.

    Required body: title (str)

    Optional: description, lever_name, priority, assignee_id,
              due_date (ISO), option_id, option_lever_action_id
    """
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    if not _can_write(db, user, project_id):
        return JSONResponse({"error": "Insufficient role"}, status_code=403)

    case = _require_case(db, project_id, case_id)
    if not case:
        return JSONResponse({"error": "Not found"}, status_code=404)

    body = await request.json()
    title = (body.get("title") or "").strip()
    if not title:
        return JSONResponse({"error": "title is required"}, status_code=400)

    priority = body.get("priority", "medium")
    if priority not in EXECUTION_TASK_PRIORITIES:
        return JSONResponse({"error": f"Invalid priority '{priority}'"}, status_code=400)

    lever = body.get("lever_name")
    if lever and lever not in ("people", "process", "system", "data", "budget", "roadmap"):
        return JSONResponse({"error": f"Invalid lever_name '{lever}'"}, status_code=400)

    due_date = None
    if body.get("due_date"):
        try:
            from dateutil import parser as _dp
            due_date = _dp.parse(body["due_date"])
        except Exception:
            return JSONResponse({"error": "Invalid due_date format (ISO 8601)"}, status_code=400)

    task = ExecutionTask(
        case_id=case_id,
        option_id=body.get("option_id"),
        option_lever_action_id=body.get("option_lever_action_id"),
        title=title,
        description=(body.get("description") or "").strip() or None,
        lever_name=lever,
        priority=priority,
        assignee_id=body.get("assignee_id"),
        due_date=due_date,
        created_by=user.id,
        tenant_id="default",
    )
    db.add(task)
    db.flush()
    if case.downstream_action_id is None and case.status in ("validated", "executing", "monitoring"):
        case.downstream_action_id = task.id
    log_action(db, user, "created",
               f"ExecutionTask created for Case #{case_id}: {title!r}",
               entity_type="execution_task", entity_id=str(task.id),
               project_id=project_id)
    db.commit()
    db.refresh(task)
    return JSONResponse(_serialize_task(task), status_code=201)


@router.get("/{project_id}/decisions/{case_id}/tasks/{task_id}")
def get_task(
    request: Request,
    project_id: int,
    case_id: int,
    task_id: int,
    db: Session = Depends(get_db),
):
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    task = db.query(ExecutionTask).filter(
        ExecutionTask.id == task_id,
        ExecutionTask.case_id == case_id,
    ).first()
    if not task:
        return JSONResponse({"error": "Task not found"}, status_code=404)

    umap = {task.assignee_id: task.assignee.display_name or task.assignee.username} \
           if task.assignee_id and task.assignee else {}
    return JSONResponse(_serialize_task(task, umap))


@router.patch("/{project_id}/decisions/{case_id}/tasks/{task_id}")
async def update_task(
    request: Request,
    project_id: int,
    case_id: int,
    task_id: int,
    db: Session = Depends(get_db),
):
    """
    Update an ExecutionTask.

    Editable fields: title, description, lever_name, priority,
                     assignee_id, due_date, status, completion_pct,
                     blockage_reason, completion_note

    Special transitions:
      status → "in_progress"  sets started_at if not already set
      status → "done"          sets completed_at; clears blockage
      status → "blocked"       sets blockage_reported_at; auto-creates
                               DriftEvent Type 1 if case has a projection
      status → "cancelled"     allowed any time
    """
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    if not _can_write(db, user, project_id):
        return JSONResponse({"error": "Insufficient role"}, status_code=403)

    task = db.query(ExecutionTask).filter(
        ExecutionTask.id == task_id,
        ExecutionTask.case_id == case_id,
    ).first()
    if not task:
        return JSONResponse({"error": "Task not found"}, status_code=404)

    body = await request.json()
    changed = []

    for field in ("title", "description", "lever_name",
                  "completion_note", "blockage_reason"):
        if field in body:
            val = (body[field] or "").strip() or None
            setattr(task, field, val)
            changed.append(field)

    if "priority" in body:
        p = body["priority"]
        if p not in EXECUTION_TASK_PRIORITIES:
            return JSONResponse({"error": f"Invalid priority '{p}'"}, status_code=400)
        task.priority = p
        changed.append("priority")

    if "assignee_id" in body:
        task.assignee_id = body["assignee_id"]
        changed.append("assignee_id")

    if "completion_pct" in body:
        pct = body["completion_pct"]
        if pct is not None:
            pct = max(0, min(100, int(pct)))
        task.completion_pct = pct
        changed.append("completion_pct")

    if "due_date" in body:
        if body["due_date"]:
            try:
                from dateutil import parser as _dp
                task.due_date = _dp.parse(body["due_date"])
            except Exception:
                return JSONResponse({"error": "Invalid due_date"}, status_code=400)
        else:
            task.due_date = None
        changed.append("due_date")

    # ── Status transition ─────────────────────────────────────────────────
    if "status" in body:
        new_status = body["status"]
        if new_status not in EXECUTION_TASK_STATUSES:
            return JSONResponse({"error": f"Invalid status '{new_status}'"}, status_code=400)

        old_status = task.status
        task.status = new_status
        changed.append(f"status:{old_status}→{new_status}")

        now = utcnow()

        if new_status == "in_progress" and not task.started_at:
            task.started_at = now

        elif new_status == "done":
            task.completed_at  = now
            task.completion_pct = 100
            task.blockage_reason = None
            task.blockage_reported_at = None

        elif new_status == "blocked":
            task.blockage_reported_at = now
    task.updated_at = utcnow()
    log_action(db, user, "updated",
               f"ExecutionTask #{task_id} updated — {', '.join(changed)}",
               entity_type="execution_task", entity_id=str(task_id),
               project_id=project_id)
    db.commit()
    db.refresh(task)

    # P3 — trigger drift check on terminal / risk status transitions
    if "status:" in " ".join(changed):
        new_st = body.get("status")
        if new_st in ("done", "blocked", "cancelled"):
            try:
                from packages.decisions.services.execution_drift_service import (
                    on_task_status_changed,
                )
                events = on_task_status_changed(
                    db, case_id=case_id, task_id=task_id, new_status=new_st, user_id=user.id,
                    blockage_reason=body.get("blockage_reason") or task.blockage_reason, title=task.title)
                if new_st == "blocked" and events:
                    task.drift_event_id = events[-1].id
                db.commit()
            except Exception as _drift_exc:
                import logging as _lg
                _lg.getLogger("strada.decisions").warning(
                    "execution_drift hook failed for task #%d: %s", task_id, _drift_exc
                )

    umap = {task.assignee_id: task.assignee.display_name or task.assignee.username} \
           if task.assignee_id and task.assignee else {}
    return JSONResponse(_serialize_task(task, umap))


@router.delete("/{project_id}/decisions/{case_id}/tasks/{task_id}")
def delete_task(
    request: Request,
    project_id: int,
    case_id: int,
    task_id: int,
    db: Session = Depends(get_db),
):
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    if not _can_write(db, user, project_id):
        return JSONResponse({"error": "Insufficient role"}, status_code=403)

    task = db.query(ExecutionTask).filter(
        ExecutionTask.id == task_id,
        ExecutionTask.case_id == case_id,
    ).first()
    if not task:
        return JSONResponse({"error": "Task not found"}, status_code=404)

    db.delete(task)
    log_action(db, user, "deleted",
               f"ExecutionTask #{task_id} deleted from Case #{case_id}",
               entity_type="execution_task", entity_id=str(task_id),
               project_id=project_id)
    db.commit()
    return JSONResponse({"deleted": True, "task_id": task_id})


@router.post("/{project_id}/decisions/{case_id}/tasks/seed")
def seed_tasks_from_option(
    request: Request,
    project_id: int,
    case_id: int,
    db: Session = Depends(get_db),
):
    """
    Auto-create one ExecutionTask per OptionLeverAction of the selected option.

    Looks for the option with status='selected' on this case.
    Does NOT overwrite existing tasks (idempotent — skips already-seeded levers).

    Returns {created: N, skipped: N, option_id: int}
    """
    user = _auth(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    if not _can_write(db, user, project_id):
        return JSONResponse({"error": "Insufficient role"}, status_code=403)

    case = _require_case(db, project_id, case_id)
    if not case:
        return JSONResponse({"error": "Not found"}, status_code=404)

    if case.status not in ("validated", "executing", "monitoring"):
        return JSONResponse({"error": "The decision is not signed yet: its tasks start after the signature"},
                            status_code=409)

    from core.models import DecisionOption, OptionLeverAction

    selected = db.query(DecisionOption).filter(
        DecisionOption.case_id == case_id,
        DecisionOption.status == "selected",
    ).first()

    if not selected:
        return JSONResponse(
            {"error": "No selected option — select an option before seeding tasks"},
            status_code=400,
        )

    lever_actions = db.query(OptionLeverAction).filter(
        OptionLeverAction.option_id == selected.id
    ).all()

    if not lever_actions:
        return JSONResponse(
            {"error": "Selected option has no lever actions to seed from"},
            status_code=400,
        )

    # Which levers already have tasks for this option?
    existing = {
        t.option_lever_action_id
        for t in db.query(ExecutionTask).filter(
            ExecutionTask.case_id == case_id,
            ExecutionTask.option_id == selected.id,
        ).all()
        if t.option_lever_action_id
    }

    created, skipped = 0, 0
    for la in lever_actions:
        if la.id in existing:
            skipped += 1
            continue
        task = ExecutionTask(
            case_id=case_id,
            option_id=selected.id,
            option_lever_action_id=la.id,
            title=la.action_label,
            lever_name=la.lever_name,
            priority="medium",
            created_by=user.id,
            tenant_id="default",
        )
        db.add(task)
        created += 1

    if created:
        db.flush()
        if case.downstream_action_id is None:       # DOM-DL principle 2: the decision has a traceable consequence
            first = db.query(ExecutionTask.id).filter(ExecutionTask.case_id == case_id).order_by(
                ExecutionTask.id).first()
            case.downstream_action_id = first[0] if first else None
        log_action(db, user, "created",
                   f"Seeded {created} execution task(s) from option #{selected.id} "
                   f"for Case #{case_id}",
                   entity_type="execution_task", entity_id=str(case_id),
                   project_id=project_id)
        db.commit()

    return JSONResponse({
        "option_id": selected.id,
        "created":   created,
        "skipped":   skipped,
        "total":     created + skipped,
    })
