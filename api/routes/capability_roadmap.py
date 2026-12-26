"""Capability roadmap: what is planned against each capability, derived from realization plans and effects."""
import logging

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from core.auth import get_current_user, get_project_role, get_sidebar_context
from core.database import get_db
from core.models import Project
from packages.matrices.services import re_effect_service

router = APIRouter(prefix="/projects/{project_id}", tags=["capability-roadmap"])
logger = logging.getLogger("strada.capability_roadmap")


@router.get("/capability-roadmap", response_class=HTMLResponse)
def capability_roadmap_page(request: Request, project_id: int, db: Session = Depends(get_db)):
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
    ctx.update({
        "request": request, "current_user": user, "role": role, "user_project_role": role,
        "rows": re_effect_service.capability_roadmap(db, project_id=project_id),
        "dependencies": re_effect_service.dependency_report(db, project_id=project_id),
        "data_context": "re",
    })
    return request.app.state.templates.TemplateResponse(request, "nodes/capability_roadmap.html", ctx)
