"""
DC Dashboard API v1 — 10 endpoints (GAP-01, v0.20)

Base: /api/v1/projects/{project_id}/dc-dashboard
"""
from core.timeutil import utcnow

import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session
from packages.core.auth.api_deps import require_api_user, require_project_member

from core.database import get_db
from core.models import DC_DO_CYCLE_STATES
from packages.dc_dashboard.services.state_service import (
    get_dc_state,
    update_dc_state,
    get_dc_history,
    get_project_dc_overview,
    assign_accountability,
    assign_dc_analyst,
    notify_dc_modified,
    DO_CYCLE_ORDER,
)

logger = logging.getLogger("strada.dc_dashboard.api")

router = APIRouter(
    prefix="/api/v1/projects/{project_id}/dc-dashboard",
    tags=["dc-dashboard"],
    dependencies=[Depends(require_project_member())],
)


# ── Schemas ───────────────────────────────────────────────────────────────────

class DCStateUpdateRequest(BaseModel):
    dimension:        str
    new_value:        str
    ppsd_sub:         Optional[str]  = None
    analyst_note:     Optional[str]  = None
    signal_ids:       Optional[list] = None
    budget_allocated: Optional[int]  = None
    budget_consumed:  Optional[int]  = None
    budget_projected: Optional[int]  = None
    budget_currency:  str            = "EUR"


def _require_dc(db: Session, dc_id: str) -> None:
    """404 for a capability that is not in the DOM taxonomy (it used to end in a foreign-key 500)."""
    from core.models import DOMNode
    if db.get(DOMNode, dc_id) is None:
        raise HTTPException(status_code=404, detail=f"Unknown Data Capability: {dc_id}")


class CommitmentLevelRequest(BaseModel):
    ppsd_sub:     str                      # people | process | system | data
    which:        str = "target"           # "current" (where we stand today) | "target" (wanted by management)
    level:        Optional[str] = None     # leading | on_par | basic | absent; None clears it
    analyst_note: Optional[str] = None     # the "why" of that level; None leaves the stored note untouched


class AccountabilityRequest(BaseModel):
    role:             str
    party_type:       str
    user_id:          Optional[int]  = None
    org_unit_id:      Optional[int]  = None
    party_name:       Optional[str]  = None
    governance_model: str            = "centralized"
    notes:            Optional[str]  = None


class DOCycleAdvanceRequest(BaseModel):
    analyst_note: Optional[str]  = None
    signal_ids:   Optional[list] = None


class AssignAnalystRequest(BaseModel):
    analyst_user_id: Optional[int] = None  # None = unassign


# ── Endpoints ─────────────────────────────────────────────────────────────────

@router.get("/")
def get_project_overview(project_id: int, db: Session = Depends(get_db)):
    overview = get_project_dc_overview(db, project_id=project_id)
    return {"data": overview, "meta": {"total": len(overview), "project_id": project_id}}


@router.get("/summary")
def get_project_summary(project_id: int, db: Session = Depends(get_db)):
    overview = get_project_dc_overview(db, project_id=project_id)
    counts: dict = {}
    for row in overview:
        s = row["do_cycle_state"]
        counts[s] = counts.get(s, 0) + 1
    total = len(overview)
    transmitted = counts.get("plan_transmitted", 0)
    return {"data": {
        "total_dc":         total,
        "plan_transmitted": transmitted,
        "completion_pct":   round(transmitted / total * 100) if total else 0,
        "by_state":         counts,
    }}


@router.put("/{dc_id}/state")
def update_state(
    project_id: int, dc_id: str,
    body: DCStateUpdateRequest,
    db: Session = Depends(get_db),
    current_user = Depends(require_api_user),
):
    _require_dc(db, dc_id)
    try:
        result = update_dc_state(
            db,
            project_id=project_id, dc_anchor_id=dc_id,
            dimension=body.dimension, new_value=body.new_value,
            ppsd_sub=body.ppsd_sub, analyst_note=body.analyst_note,
            signal_ids=body.signal_ids, changed_by="api",
            budget_allocated=body.budget_allocated,
            budget_consumed=body.budget_consumed,
            budget_projected=body.budget_projected,
            budget_currency=body.budget_currency,
            user_id=current_user.id,
        )
        # Notify the responsible analyst if they are not the one making the change
        notify_dc_modified(db, project_id=project_id, dc_anchor_id=dc_id,
                           modified_by_user_id=current_user.id)
        db.commit()
        return {"data": {"dimension": body.dimension, "new_value": body.new_value,
                         "version": result["history"].version}}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.put("/{dc_id}/commitment")
def update_commitment_level(
    project_id: int, dc_id: str,
    body: CommitmentLevelRequest,
    db: Session = Depends(get_db),
    current_user = Depends(require_api_user),
):
    """Set the current level or the target level of one PPSD dimension of a DC, with its justification.
    The commitment status is recomputed from the gap between the two."""
    from packages.dc_dashboard.services.state_service import set_ppsd_level
    _require_dc(db, dc_id)
    try:
        res = set_ppsd_level(
            db, project_id=project_id, dc_anchor_id=dc_id, ppsd_sub=body.ppsd_sub,
            which=body.which, level=body.level or None, note=body.analyst_note,
            changed_by=current_user.display_name or current_user.username, user_id=current_user.id,
        )
        notify_dc_modified(db, project_id=project_id, dc_anchor_id=dc_id,
                           modified_by_user_id=current_user.id)
        db.commit()
        return {"data": {"ppsd_sub": body.ppsd_sub, "which": body.which, "level": body.level or None,
                         "status": res["indicator"].current_value}}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


class AssignManyRequest(BaseModel):
    assignments: dict          # {dc id: user id, or null}


@router.post("/assign-many")
def assign_many_dcs(
    project_id: int,
    body: AssignManyRequest,
    db: Session = Depends(get_db),
    current_user = Depends(require_api_user),
):
    """Holders for many DCs at once (project admin only). Returns what each line was before: sent back, it undoes."""
    from core.auth import is_project_admin, log_action
    from packages.projects.services.setup_service import assign_many
    if not is_project_admin(current_user, project_id, db):
        raise HTTPException(status_code=403, detail="Project admin required.")
    try:
        out = assign_many(db, project_id, body.assignments, current_user.id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    log_action(db, current_user, "updated", f"DC holders set for {out['changed']} capabilities",
               entity_type="project", entity_id=str(project_id), project_id=project_id)
    db.commit()
    return {"data": out}


@router.post("/{dc_id}/assign")
def assign_analyst(
    project_id: int, dc_id: str,
    body: AssignAnalystRequest,
    db: Session = Depends(get_db),
    current_user = Depends(require_api_user),
):
    """
    Assigns a responsible analyst to a DC (project admin only).
    Pass analyst_user_id=null to unassign.
    """
    from core.auth import is_project_admin
    if not is_project_admin(current_user, project_id, db):
        raise HTTPException(status_code=403, detail="Project admin required.")
    try:
        result = assign_dc_analyst(
            db,
            project_id=project_id,
            dc_anchor_id=dc_id,
            analyst_user_id=body.analyst_user_id,
            assigned_by_user_id=current_user.id,
        )
        db.commit()
        return {"data": result}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/notifications")
def get_notifications(
    project_id: int,
    unread_only: bool = True,
    limit: int = 50,
    db: Session = Depends(get_db),
    current_user = Depends(require_api_user),
):
    """Analyst-to-analyst notifications for the current user on this project."""
    from core.models import ProjectNotification
    q = (
        db.query(ProjectNotification)
        .filter(
            ProjectNotification.project_id   == project_id,
            ProjectNotification.recipient_id == current_user.id,
        )
    )
    if unread_only:
        q = q.filter(ProjectNotification.read_at == None)
    notifs = q.order_by(ProjectNotification.created_at.desc()).limit(limit).all()
    return {"data": [
        {
            "id":          n.id,
            "type":        n.type,
            "object_type": n.object_type,
            "object_id":   n.object_id,
            "message":     n.message,
            "sender_id":   n.sender_id,
            "sender_name": n.sender.display_name if n.sender else None,
            "created_at":  n.created_at.isoformat(),
            "read_at":     n.read_at.isoformat() if n.read_at else None,
        }
        for n in notifs
    ], "meta": {"total": len(notifs), "unread_only": unread_only}}


@router.post("/notifications/mark-read")
def mark_notifications_read(
    project_id: int,
    db: Session = Depends(get_db),
    current_user = Depends(require_api_user),
):
    """Mark all unread notifications as read."""
    from core.models import ProjectNotification
    db.query(ProjectNotification).filter(
        ProjectNotification.project_id   == project_id,
        ProjectNotification.recipient_id == current_user.id,
        ProjectNotification.read_at      == None,
    ).update({"read_at": utcnow()})
    db.commit()
    return {"data": {"marked_read": True}}


# Fixed segment before the dynamic /{dc_id}/history route (invariant 7): declared after it,
# /sdri/history was answered by the DC history endpoint with dc_id='sdri'.
@router.get("/sdri/history")
def get_sdri_history(
    project_id: int,
    limit: int = 90,
    db: Session = Depends(get_db),
):
    """SDRI snapshot history for trend charts (oldest→newest)."""
    from packages.dc_dashboard.services.state_service import get_sdri_history as _sdri_history
    data = _sdri_history(db, project_id=project_id, limit=limit)
    return {"data": data, "meta": {"count": len(data)}}


@router.get("/{dc_id}/history")
def get_history(
    project_id: int, dc_id: str,
    dimension: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    entries = get_dc_history(db, project_id=project_id, dc_anchor_id=dc_id,
                             dimension=dimension, limit=limit)
    data = [{
        "version":        e.version,
        "dimension":      e.dimension,
        "ppsd_sub":       e.ppsd_sub,
        "previous_value": e.previous_value,
        "new_value":      e.new_value,
        "changed_by":     e.changed_by,
        "changed_at":     e.changed_at.isoformat() if e.changed_at else None,
        "change_reason":  e.change_reason,
    } for e in entries]
    return {"data": data, "meta": {"total": len(data), "dc_anchor_id": dc_id}}


@router.get("/{dc_id}/accountability")
def get_accountability(project_id: int, dc_id: str, db: Session = Depends(get_db)):
    from core.models import DCAccountability
    entries = (
        db.query(DCAccountability)
        .filter(DCAccountability.project_id == project_id,
                DCAccountability.dc_anchor_id == dc_id,
                DCAccountability.valid_to == None)
        .limit(200)
        .all()
    )
    return {"data": [{
        "id": e.id, "role": e.role, "party_type": e.party_type,
        "user_id": e.user_id, "org_unit_id": e.org_unit_id,
        "party_name": e.party_name, "governance_model": e.governance_model,
        "notes": e.notes,
        "assigned_at": e.assigned_at.isoformat() if e.assigned_at else None,
    } for e in entries]}


@router.post("/{dc_id}/accountability")
def post_accountability(
    project_id: int, dc_id: str,
    body: AccountabilityRequest,
    db: Session = Depends(get_db),
    current_user = Depends(require_api_user),
):
    try:
        acc = assign_accountability(
            db, project_id=project_id, dc_anchor_id=dc_id,
            role=body.role, party_type=body.party_type,
            user_id=body.user_id, org_unit_id=body.org_unit_id,
            party_name=body.party_name, governance_model=body.governance_model,
            notes=body.notes,
        )
        db.commit()
        return {"data": {"id": acc.id, "role": acc.role, "party_type": acc.party_type}}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/{dc_id}/do-cycle/advance")
def advance_do_cycle(
    project_id: int, dc_id: str,
    body: DOCycleAdvanceRequest,
    db: Session = Depends(get_db),
    current_user = Depends(require_api_user),
):
    from core.models import DCStateIndicator
    current_ind = (
        db.query(DCStateIndicator)
        .filter(DCStateIndicator.project_id == project_id,
                DCStateIndicator.dc_anchor_id == dc_id,
                DCStateIndicator.dimension == "do_cycle")
        .first()
    )
    current_state = current_ind.current_value if current_ind else "not_started"

    if current_state == "plan_transmitted":
        raise HTTPException(status_code=409,
            detail="DO Cycle is already at terminal state 'plan_transmitted'.")

    next_state = DC_DO_CYCLE_STATES[DO_CYCLE_ORDER[current_state] + 1]
    try:
        update_dc_state(db, project_id=project_id, dc_anchor_id=dc_id,
                        dimension="do_cycle", new_value=next_state,
                        analyst_note=body.analyst_note, signal_ids=body.signal_ids,
                        changed_by="api")
        db.commit()
        pct = round(DO_CYCLE_ORDER[next_state] / (len(DC_DO_CYCLE_STATES) - 1) * 100)
        return {"data": {"previous_state": current_state, "new_state": next_state,
                         "progress_pct": pct, "terminal": next_state == "plan_transmitted"}}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/sdri")
def get_sdri(project_id: int, db: Session = Depends(get_db)):
    """Current SDRI scores computed on-the-fly (not persisted)."""
    from packages.dc_dashboard.services.state_service import compute_sdri
    data = compute_sdri(db, project_id=project_id)
    return {"data": data}


# Fixed segments must be declared before this dynamic route (otherwise they are parsed as its parameter).
@router.get("/{dc_id}")
def get_dc(project_id: int, dc_id: str, db: Session = Depends(get_db)):
    return {"data": get_dc_state(db, project_id=project_id, dc_anchor_id=dc_id)}


@router.post("/sdri/snapshot")
def create_snapshot(
    project_id: int,
    force: bool = False,
    notes: str = None,
    db: Session = Depends(get_db),
    current_user = Depends(require_api_user),
):
    """Persist an SDRI snapshot. Skips if one already exists today (unless force=True)."""
    from packages.dc_dashboard.services.state_service import take_sdri_snapshot
    snap = take_sdri_snapshot(db, project_id=project_id, notes=notes, force=force)
    db.commit()
    return {"data": {
        "id":         snap.id,
        "sdri_score": snap.sdri_score,
        "snapshot_at": snap.snapshot_at.isoformat(),
        "is_new":     True,
    }}


