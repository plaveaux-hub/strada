"""Critical path of the Data Office roadmap: realizations against the Data Capabilities they need."""
import logging
import re

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy.orm import Session

from core.auth import get_current_user, get_project_role, get_sidebar_context
from core.database import get_db
from core.models import Project

router = APIRouter(prefix="/projects/{project_id}", tags=["critical-path"])
logger = logging.getLogger("strada.critical_path")


def _delays(raw: str) -> dict:
    """"12:3,15:-1" → {12: 3, 15: -1} (realization id: months); anything else is ignored."""
    out = {}
    for part in (raw or "").split(","):
        m = re.fullmatch(r"\s*(\d+)\s*:\s*(-?\d{1,2})\s*", part)
        if m and m.group(2) != "0":
            out[int(m.group(1))] = max(-24, min(36, int(m.group(2))))
    return out


@router.get("/critical-path", response_class=HTMLResponse)
def critical_path_page(request: Request, project_id: int, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        return HTMLResponse("Not found", status_code=404)
    role = get_project_role(db, user, project_id)
    if role is None:
        return HTMLResponse("Forbidden", status_code=403)
    ctx = get_sidebar_context(db, project_id)
    ctx.update({"request": request, "current_user": user, "role": role, "user_project_role": role,
                "project": project, "data_context": "re"})
    return request.app.state.templates.TemplateResponse(request, "nodes/critical_path.html", ctx)


@router.get("/critical-path/data", response_class=JSONResponse)
def critical_path_data(request: Request, project_id: int, delay: str = "", db: Session = Depends(get_db)):
    """Plan as entered and plan with dependencies honoured; ``delay=RE_ID:MONTHS,...`` for a what-if."""
    from packages.matrices.services.critical_path_service import project_critical_path
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    if not db.query(Project).filter(Project.id == project_id).first():
        return JSONResponse({"error": "Project not found"}, status_code=404)
    if get_project_role(db, user, project_id) is None:
        return JSONResponse({"error": "Forbidden"}, status_code=403)
    return project_critical_path(db, project_id, _delays(delay))


@router.get("/critical-path/proposals", response_class=JSONResponse)
def critical_path_proposals(request: Request, project_id: int, db: Session = Depends(get_db)):
    """Pending needs and effects proposed from the IDF matrix, for review one by one."""
    from packages.matrices.services import need_proposal_service
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    if get_project_role(db, user, project_id) is None:
        return JSONResponse({"error": "Forbidden"}, status_code=403)
    return {"data": need_proposal_service.pending(db, project_id=project_id)}


@router.post("/critical-path/proposals", response_class=JSONResponse)
def critical_path_propose(request: Request, project_id: int, db: Session = Depends(get_db)):
    """Derive pending needs (DC → RE reliance) and effects from the IDF matrix. Nothing is applied."""
    from packages.matrices.services import need_proposal_service
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    if get_project_role(db, user, project_id) not in ("admin", "analyst"):
        return JSONResponse({"error": "Analyst or admin role required"}, status_code=403)
    out = need_proposal_service.propose(db, project_id=project_id, user_id=user.id)
    return {"data": out, "pending": need_proposal_service.pending(db, project_id=project_id)}
