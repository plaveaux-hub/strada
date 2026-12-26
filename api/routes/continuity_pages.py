"""
Doctrine-continuity page routes (Jinja2).

  GET /projects/{project_id}/continuity   continuity_page

Mutations go through the JSON API in api/routes/continuity.py via apiFetch.
"""
import logging

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session, joinedload

from core.auth import get_current_user, get_project_role
from core.database import get_db
from core.models import DOMNode, Project, ProjectMember
from core.models.continuity import (
    EXCOM_OUTCOMES, FRAMEWORK_RATINGS, LEGACY_KINDS, LEGACY_STATUSES,
    OPERATING_MODES, RUPTURE_TRIGGERS, Framework, FrameworkCoverage,
    LegacyItem, OperatingModelEpoch,
)
from packages.continuity.services import continuity_service as svc

logger = logging.getLogger("strada.continuity_pages")
router = APIRouter(tags=["continuity-pages"])

_WRITE_ROLES = {"analyst", "admin", "admin_projet", "admin_strada"}


@router.get("/{project_id}/continuity", response_class=HTMLResponse)
def continuity_page(request: Request, project_id: int, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        return RedirectResponse(url="/", status_code=302)
    role = get_project_role(db, user, project_id)
    if not role:
        return RedirectResponse(url="/", status_code=302)

    epochs = (db.query(OperatingModelEpoch).filter(OperatingModelEpoch.project_id == project_id)
              .order_by(OperatingModelEpoch.started_on).all())
    legacy = (db.query(LegacyItem).filter(LegacyItem.project_id == project_id)
              .order_by(LegacyItem.status == "decommissioned", LegacyItem.id).all())
    frameworks = []
    for fw in db.query(Framework).filter(Framework.project_id == project_id).order_by(Framework.name).all():
        cov = db.query(FrameworkCoverage).filter(FrameworkCoverage.framework_id == fw.id).all()
        frameworks.append({"fw": fw, "coverage": sorted(cov, key=lambda c: c.dc_anchor_id)})
    dcs = (db.query(DOMNode).filter(DOMNode.level.in_(("l2_capability", "l3_sub_capability")))
           .order_by(DOMNode.sort_order, DOMNode.id).all())
    members = (db.query(ProjectMember).options(joinedload(ProjectMember.user))
               .filter(ProjectMember.project_id == project_id).all())

    return request.app.state.templates.TemplateResponse(
        request, "continuity/index.html",
        {
            "request": request, "project": project, "user": user, "current_user": user, "role": role,
            "is_writer": role in _WRITE_ROLES,
            "is_admin": role in ("admin", "admin_projet", "admin_strada"),
            "report": svc.continuity_report(db, project_id),
            "debt": svc.legacy_debt(db, project_id),
            "epochs": epochs, "legacy": legacy, "frameworks": frameworks,
            "dcs": [{"id": d.id, "label": d.label_en} for d in dcs],
            "members": members,
            "operating_modes": OPERATING_MODES, "rupture_triggers": RUPTURE_TRIGGERS,
            "legacy_kinds": LEGACY_KINDS, "legacy_statuses": LEGACY_STATUSES,
            "framework_ratings": FRAMEWORK_RATINGS, "excom_outcomes": EXCOM_OUTCOMES,
            "project_id": project_id,
        },
    )
