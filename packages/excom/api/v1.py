"""
EXCOM Dashboard API v1 — 6 endpoints (GAP-04, v0.21)

Base: /api/v1/projects/{project_id}/excom
"""

import logging
from fastapi import APIRouter, Depends, Response
from packages.core.auth.api_deps import require_project_member
from sqlalchemy.orm import Session
from core.database import get_db
from packages.excom.services.excom_service import get_excom_payload

logger = logging.getLogger("strada.excom.api")

router = APIRouter(
    prefix="/api/v1/projects/{project_id}/excom",
    tags=["excom"],
    dependencies=[Depends(require_project_member())],
)


@router.get("/")
def get_excom(project_id: int, db: Session = Depends(get_db)):
    """Full EXCOM payload — all 4 views."""
    payload = get_excom_payload(db, project_id=project_id)
    return {"data": payload}


@router.get("/bt-alignment")
def get_bt_alignment(project_id: int, db: Session = Depends(get_db)):
    """BT Alignment view only."""
    from packages.excom.services.excom_service import get_bt_alignment
    data = get_bt_alignment(db, project_id=project_id)
    return {"data": data, "meta": {"total": len(data)}}


@router.get("/roadmap-exposure")
def get_roadmap_exposure(project_id: int, db: Session = Depends(get_db)):
    """Roadmap Exposure view only."""
    from packages.excom.services.excom_service import get_roadmap_exposure
    data = get_roadmap_exposure(db, project_id=project_id)
    return {"data": data, "meta": {"total": len(data)}}


@router.get("/budget-risk")
def get_budget_risk(project_id: int, db: Session = Depends(get_db)):
    """Budget/Risk Portfolio view only."""
    from packages.excom.services.excom_service import get_budget_risk
    data = get_budget_risk(db, project_id=project_id)
    return {"data": data}


@router.get("/tensions")
def get_tensions(project_id: int, db: Session = Depends(get_db)):
    """Tensions EXCOM view only."""
    from packages.excom.services.excom_service import get_tensions_excom
    data = get_tensions_excom(db, project_id=project_id)
    return {"data": data, "meta": {"total": len(data)}}


@router.get("/export/pdf")
def export_pdf(project_id: int, db: Session = Depends(get_db)):
    """Export EXCOM dashboard as PDF (reportlab)."""
    from packages.excom.services.pdf_service import generate_excom_pdf
    from core.models import Project
    project = db.query(Project).filter(Project.id == project_id).first()
    project_name = project.name if project else f"project_{project_id}"
    safe_name = "".join(c if c.isalnum() or c in "-_ " else "_"
                        for c in project_name).strip()[:40]

    payload = get_excom_payload(db, project_id=project_id)
    pdf_bytes = generate_excom_pdf(payload)

    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition":
                f'attachment; filename="STRADA_EXCOM_{safe_name}.pdf"',
            "Content-Length": str(len(pdf_bytes)),
        },
    )
