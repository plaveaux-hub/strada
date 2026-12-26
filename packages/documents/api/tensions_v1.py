"""
Tension API v1 — GAP-05 complete (v0.22)

Base: /api/v1/projects/{project_id}/tensions
"""
from core.timeutil import utcnow

import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session
from packages.core.auth.api_deps import require_api_user

from core.database import get_db
from packages.documents.services.tension_service import (
    detect_tensions_for_anchor,
    get_tensions_for_project,
    get_tension_summary,
    resolve_tension,
    _tension_to_dict,
)

logger = logging.getLogger("strada.tensions.api")

router = APIRouter(
    prefix="/api/v1/projects/{project_id}/tensions",
    tags=["tensions"],
)


class ResolveTensionRequest(BaseModel):
    resolved_by:     str
    resolution_note: str

class AcknowledgeRequest(BaseModel):
    acknowledged_by: str
    analyst_note:    Optional[str] = None

class EscalateRequest(BaseModel):
    escalated_by: str
    analyst_note: Optional[str] = None


@router.get("/")
def list_tensions(
    project_id: int,
    dc_anchor_id: Optional[str] = Query(None),
    status: str = Query("active"),
    limit: int = Query(100, ge=1, le=500),
    db: Session = Depends(get_db),
):
    tensions = get_tensions_for_project(
        db, project_id=project_id,
        dc_anchor_id=dc_anchor_id,
        status=status, limit=limit,
    )
    return {"data": tensions, "meta": {"total": len(tensions), "status": status}}


@router.get("/summary")
def tension_summary(project_id: int, db: Session = Depends(get_db),
    current_user = Depends(require_api_user)):
    return {"data": get_tension_summary(db, project_id=project_id)}


@router.post("/detect/{dc_anchor_id}")
def detect_for_anchor(project_id: int, dc_anchor_id: str, db: Session = Depends(get_db),
    current_user = Depends(require_api_user)):
    tensions = detect_tensions_for_anchor(db, dc_anchor_id=dc_anchor_id, project_id=project_id)
    db.commit()
    return {"data": tensions, "meta": {"dc_anchor_id": dc_anchor_id, "new_tensions": len(tensions)}}


@router.post("/refresh")
def refresh_all_tensions(project_id: int, db: Session = Depends(get_db),
    current_user = Depends(require_api_user)):
    from core.models import Signal
    from sqlalchemy import distinct
    anchors = db.query(distinct(Signal.dc_anchor_id)).filter(
        Signal.project_id == project_id, Signal.status == "validated"
    ).all()
    total_new = 0
    for (anchor_id,) in anchors:
        if anchor_id:
            total_new += len(detect_tensions_for_anchor(db, dc_anchor_id=anchor_id, project_id=project_id))
    db.commit()
    return {"data": {"anchors_scanned": len(anchors), "new_tensions": total_new}}


@router.get("/{tension_id}")
def get_tension(project_id: int, tension_id: int, db: Session = Depends(get_db),
    current_user = Depends(require_api_user)):
    from core.models import SignalTension
    t = db.query(SignalTension).filter(
        SignalTension.id == tension_id, SignalTension.project_id == project_id
    ).first()
    if not t:
        raise HTTPException(status_code=404, detail="Tension not found")
    return {"data": _tension_to_dict(t, db=db)}


@router.post("/{tension_id}/resolve")
def resolve(project_id: int, tension_id: int, body: ResolveTensionRequest, db: Session = Depends(get_db),
    current_user = Depends(require_api_user)):
    tension = resolve_tension(db, tension_id=tension_id, resolved_by=body.resolved_by, resolution_note=body.resolution_note)
    if not tension:
        raise HTTPException(status_code=404, detail="Tension not found or already resolved/superseded")
    db.commit()
    return {"data": {"tension_id": tension.id, "status": tension.status}}


@router.post("/{tension_id}/acknowledge")
def acknowledge(project_id: int, tension_id: int, body: AcknowledgeRequest, db: Session = Depends(get_db),
    current_user = Depends(require_api_user)):
    """Analyst acknowledges — marks as seen, tension stays active."""
    from core.models import SignalTension
    t = db.query(SignalTension).filter(
        SignalTension.id == tension_id, SignalTension.project_id == project_id
    ).first()
    if not t:
        raise HTTPException(status_code=404, detail="Tension not found")
    if t.status not in ("active",):
        raise HTTPException(status_code=400, detail=f"Cannot acknowledge tension with status '{t.status}'")
    t.acknowledged_at = utcnow()
    t.acknowledged_by = body.acknowledged_by
    if body.analyst_note:
        t.analyst_note = body.analyst_note
    db.commit()
    return {"data": {"tension_id": t.id, "status": t.status, "acknowledged": True}}


@router.post("/{tension_id}/escalate")
def escalate(project_id: int, tension_id: int, body: EscalateRequest, db: Session = Depends(get_db),
    current_user = Depends(require_api_user)):
    """Analyst escalates — flags for CDO/executive attention."""
    from core.models import SignalTension
    t = db.query(SignalTension).filter(
        SignalTension.id == tension_id, SignalTension.project_id == project_id
    ).first()
    if not t:
        raise HTTPException(status_code=404, detail="Tension not found")
    if t.status == "resolved":
        raise HTTPException(status_code=400, detail="Cannot escalate a resolved tension")
    t.status       = "escalated"
    t.escalated_at = utcnow()
    t.escalated_by = body.escalated_by
    if body.analyst_note:
        t.analyst_note = body.analyst_note
    db.commit()
    return {"data": {"tension_id": t.id, "status": t.status}}


@router.get("/by-signal/{signal_id}")
def tensions_for_signal(project_id: int, signal_id: int, db: Session = Depends(get_db),
    current_user = Depends(require_api_user)):
    from core.models import SignalTension
    from sqlalchemy import or_
    tensions = db.query(SignalTension).filter(
        SignalTension.project_id == project_id,
        SignalTension.status     == "active",
        or_(SignalTension.signal_a_id == signal_id, SignalTension.signal_b_id == signal_id),
    ).limit(200).all()
    return {"data": [_tension_to_dict(t, db=db) for t in tensions]}
