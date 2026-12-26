"""Metadata routes — document types management, tensions view, signal dashboard."""

from fastapi import HTTPException
import os, logging
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session
from core.database import get_db
from core.models import (
    Project,
)
from core.auth import get_current_user

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/projects/{project_id}/documents", tags=["documents"])


def _open_cases_by_tension(db: Session, project_id: int) -> dict:
    """{tension id: its open decision case} for the badges of the page, in one query."""
    from core.models import DecisionCase
    rows = (db.query(DecisionCase).filter(DecisionCase.project_id == project_id, DecisionCase.tension_id.isnot(None),
                                          DecisionCase.status.notin_(["closed", "abandoned"]))
            .order_by(DecisionCase.id.desc()).all())
    return {str(c.tension_id): {"case_id": c.id, "status": c.status, "title": c.title,
                                "url": f"/projects/{project_id}/decisions/{c.id}"} for c in rows}


@router.get("/tensions", response_class=HTMLResponse)
def tensions_view(request: Request, project_id: int, db: Session = Depends(get_db)):
    """Signal Tensions dashboard — all active tensions for this project."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse("/login", status_code=302)

    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise HTTPException(404, "Project not found")

    from packages.documents.services.tension_service import (
        get_tensions_for_project, get_tension_summary,
    )
    from packages.documents.services.rupture_service import check_overdue_recoveries
    if check_overdue_recoveries(db, project_id):
        db.commit()

    tensions_active   = get_tensions_for_project(db, project_id=project_id,
                                                  status="active", limit=200)
    tensions_resolved = get_tensions_for_project(db, project_id=project_id,
                                                  status="resolved", limit=50)
    summary = get_tension_summary(db, project_id=project_id)

    from core.auth import get_sidebar_context
    ctx = get_sidebar_context(db, project_id)
    ctx.update({
        "request":          request,
        "current_user":     user,
        "data_context":     "ev",
        "tensions_active":  tensions_active,
        "tensions_resolved":tensions_resolved,
        "tension_cases":    _open_cases_by_tension(db, project_id),
        "summary":          summary,
        "project":          project,
    })
    return request.app.state.templates.TemplateResponse(
        request, "documents/tensions.html", ctx)


@router.get("/arrivals", response_class=HTMLResponse)
def arrivals_view(request: Request, project_id: int, since: str = "", db: Session = Depends(get_db)):
    """Arrival timeline and latencies (V75-1 step 4): documents received per week by channel, signals created and
    validated per week, written → received and created → reviewed latencies. Read-only, any project member."""
    from datetime import date as _date
    from packages.documents.services.arrival_service import latencies, silent_channels, timeline
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse("/login", status_code=302)
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise HTTPException(404, "Project not found")
    try:
        since_d = _date.fromisoformat(since) if since else None
    except ValueError:
        since_d = None
    from core.auth import get_sidebar_context
    ctx = get_sidebar_context(db, project_id)
    ctx.update({"request": request, "current_user": user, "data_context": "ev", "project": project,
                "tl": timeline(db, project_id, since_d), "lat": latencies(db, project_id),
                "silent": silent_channels(db, project_id),
                "since": since_d.isoformat() if since_d else ""})
    return request.app.state.templates.TemplateResponse(request, "documents/arrivals.html", ctx)


@router.post("/tensions/{tension_id}/expected-recovery")
async def rupture_expected_recovery(request: Request, project_id: int, tension_id: int, db: Session = Depends(get_db)):
    """The date by which a rupture is expected to be recovered (e.g. a planned hire); passed, it raises an expired
    promise (V75-3)."""
    from core.auth import get_project_role, log_action
    from packages.documents.services.rupture_service import set_expected_recovery
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse("/login", status_code=302)
    form = await request.form()
    back = str(form.get("back") or "")
    if not back.startswith(f"/projects/{project_id}/"):        # same-project pages only (no open redirect)
        back = f"/projects/{project_id}/documents/tensions"
    if get_project_role(db, user, project_id) not in ("admin", "analyst") and getattr(user, "role", "") != "admin":
        return RedirectResponse(back, status_code=303)
    try:
        set_expected_recovery(db, project_id, tension_id, form.get("expected_recovery_on"))
    except ValueError:
        db.rollback()
        return RedirectResponse(back, status_code=303)
    log_action(db, user, "updated", f"Rupture #{tension_id}: expected recovery {form.get('expected_recovery_on') or 'cleared'}",
               entity_type="signal_tension", entity_id=str(tension_id), project_id=project_id)
    db.commit()
    return RedirectResponse(back, status_code=303)


@router.get("/signal-dashboard", response_class=HTMLResponse)
def signal_dashboard_view(request: Request, project_id: int, db: Session = Depends(get_db)):
    """Signal Intelligence Dashboard — CDO-level PPSD curve view per Business Target."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)

    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        return RedirectResponse(url="/projects", status_code=303)

    from core.auth import get_sidebar_context
    ctx = get_sidebar_context(db, project_id)
    ctx.update({
        "request":      request,
        "current_user": user,
        "data_context": "ev",
        "project":      project,
    })
    return request.app.state.templates.TemplateResponse(
        request, "documents/signal_dashboard.html", ctx)
