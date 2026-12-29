"""
Stakeholder API v1 — 6 endpoints (GAP-07, v0.22)

Base: /api/v1/projects/{project_id}/stakeholders
"""

import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from core.database import get_db
from packages.core.auth.api_deps import require_api_user
from packages.documents.services.stakeholder_service import (
    get_project_stakeholders,
    get_stakeholder_map,
    get_signal_stakeholders,
    link_stakeholder_manually,
    extract_stakeholders_from_signal,
    apply_stakeholder_extraction,
)

logger = logging.getLogger("strada.stakeholders.api")

router = APIRouter(tags=["stakeholders"], dependencies=[Depends(require_api_user)])


class ManualLinkRequest(BaseModel):
    stakeholder_id: int
    inferred_role: Optional[str] = None


# ── Endpoints ─────────────────────────────────────────────────────────────────

@router.get("/api/v1/projects/{project_id}/stakeholders")
def list_stakeholders(
    project_id:   int,
    dc_anchor_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """All stakeholders in a project, optionally filtered by DC anchor."""
    data = get_project_stakeholders(db, project_id=project_id,
                                    dc_anchor_id=dc_anchor_id)
    return {"data": data, "meta": {"total": len(data)}}


@router.get("/api/v1/projects/{project_id}/stakeholders/map")
def stakeholder_map(project_id: int, db: Session = Depends(get_db)):
    """Stakeholder map grouped by DC anchor."""
    data = get_stakeholder_map(db, project_id=project_id)
    return {"data": data, "meta": {"dc_count": len(data)}}


@router.get("/api/v1/projects/{project_id}/signals/{signal_id}/stakeholders")
def signal_stakeholders(
    project_id: int,
    signal_id:  int,
    db: Session = Depends(get_db),
):
    """Stakeholders linked to a specific signal."""
    data = get_signal_stakeholders(db, signal_id=signal_id, project_id=project_id)
    return {"data": data, "meta": {"total": len(data)}}


@router.post("/api/v1/projects/{project_id}/signals/{signal_id}/stakeholders")
def add_stakeholder_link(
    project_id: int,
    signal_id:  int,
    body:       ManualLinkRequest,
    db: Session = Depends(get_db),
):
    """Analyst manually links a stakeholder of the project to a signal."""
    try:
        link = link_stakeholder_manually(
            db,
            project_id    = project_id,
            signal_id     = signal_id,
            stakeholder_id = body.stakeholder_id,
            inferred_role = body.inferred_role,
        )
        db.commit()
        return {"data": link}
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.post("/api/v1/projects/{project_id}/signals/{signal_id}/stakeholders/extract")
def extract_for_signal(
    project_id: int,
    signal_id:  int,
    db: Session = Depends(get_db),
):
    """
    On-demand AI extraction for a specific signal (retry or manual trigger).
    Only works on people-dimension validated signals.
    """
    from core.models import Signal
    from core.models import get_setting

    sig = db.query(Signal).filter(
        Signal.id         == signal_id,
        Signal.project_id == project_id,
    ).first()
    if not sig:
        raise HTTPException(status_code=404, detail="Signal not found")
    if sig.ppsd_dimension != "people":
        raise HTTPException(status_code=422,
                            detail="Extraction only available for people-dimension signals")
    if sig.status not in ("validated", "reformulated"):
        raise HTTPException(status_code=422,
                            detail="Signal must be validated before extraction")

    api_key = get_setting(db, "anthropic_api_key")
    from core.pipeline._anthropic import unavailable_reason
    reason = unavailable_reason(db, api_key)          # a local engine needs no key
    if reason:
        raise HTTPException(status_code=400, detail=reason)

    proposals = extract_stakeholders_from_signal(sig, api_key)
    created   = apply_stakeholder_extraction(db, signal=sig, stakeholders=proposals)
    db.commit()

    return {
        "data": created,
        "meta": {"extracted": len(created), "signal_id": signal_id},
    }


@router.get("/api/v1/projects/{project_id}/stakeholders/summary")
def stakeholder_summary(project_id: int, db: Session = Depends(get_db)):
    """Quick counts for dashboard badges."""
    from core.models import OrgUnit, SignalStakeholderLink
    person_count = (
        db.query(OrgUnit)
        .filter(OrgUnit.project_id == project_id, OrgUnit.type == "person")
        .count()
    )
    link_count = (
        db.query(SignalStakeholderLink)
        .filter(SignalStakeholderLink.project_id == project_id)
        .count()
    )
    return {
        "data": {
            "stakeholder_count": person_count,
            "signal_link_count": link_count,
        }
    }
