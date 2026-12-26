"""
Scope & Pending Indicator Update API v1 — 10 endpoints (GAP-03, v0.21)

Base: /api/v1/projects/{project_id}/members/{user_id}/scopes
      /api/v1/projects/{project_id}/pending-updates
"""

import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session
from packages.core.auth.api_deps import require_api_user

from core.database import get_db
from packages.projects.services.scope_service import (
    resolve_member_access,
    grant_scope,
    revoke_scope,
    list_member_scopes,
    propose_indicator_update,
    approve_pending_update,
    reject_pending_update,
    list_pending_updates,
    get_pending_summary,
    expire_stale_pending,
)

logger = logging.getLogger("strada.scopes.api")

router = APIRouter(tags=["scopes"])


# ── Request schemas ───────────────────────────────────────────────────────────

class GrantScopeRequest(BaseModel):
    scope_type:   str
    scope_value:  str
    access_level: str
    granted_by:   int
    valid_until:  Optional[str] = None   # ISO datetime string or None
    notes:        Optional[str] = None


class ProposalRequest(BaseModel):
    dc_anchor_id:   str
    proposed_by:    int
    dimension:      str
    proposed_value: str
    ppsd_sub:       Optional[str] = None
    current_value:  Optional[str] = None
    rationale:      Optional[str] = None
    ttl_days:       int = 30


class ReviewRequest(BaseModel):
    reviewed_by:  int
    review_note:  Optional[str] = None


# ── Scope endpoints ───────────────────────────────────────────────────────────

@router.get("/api/v1/projects/{project_id}/members/{user_id}/scopes")
def get_member_scopes(
    project_id: int,
    user_id:    int,
    db: Session = Depends(get_db),
):
    """List all scope rows for a project member."""
    scopes = list_member_scopes(db, project_id=project_id, user_id=user_id)
    return {"data": scopes, "meta": {"total": len(scopes)}}


@router.post("/api/v1/projects/{project_id}/members/{user_id}/scopes")
def add_member_scope(
    project_id: int,
    user_id:    int,
    body:       GrantScopeRequest,
    db: Session = Depends(get_db),
    current_user = Depends(require_api_user),
):
    """Grant or update a scope row for a project member."""
    from datetime import datetime as _dt
    valid_until = None
    if body.valid_until:
        try:
            valid_until = _dt.fromisoformat(body.valid_until)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid valid_until format (ISO datetime)")

    try:
        scope = grant_scope(
            db,
            project_id   = project_id,
            user_id      = user_id,
            scope_type   = body.scope_type,
            scope_value  = body.scope_value,
            access_level = body.access_level,
            granted_by   = body.granted_by,
            valid_until  = valid_until,
            notes        = body.notes,
        )
        db.commit()
        return {"data": {"id": scope.id, "access_level": scope.access_level}}
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@router.delete("/api/v1/projects/{project_id}/members/{user_id}/scopes/{scope_id}")
def remove_member_scope(
    project_id: int,
    user_id:    int,
    scope_id:   int,
    db: Session = Depends(get_db),
    current_user = Depends(require_api_user),
):
    """Revoke a scope row."""
    deleted = revoke_scope(db, scope_id=scope_id, project_id=project_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Scope not found")
    db.commit()
    return {"data": {"deleted": True, "scope_id": scope_id}}


@router.get("/api/v1/projects/{project_id}/members/{user_id}/access")
def check_member_access(
    project_id:   int,
    user_id:      int,
    dc_anchor_id: Optional[str] = Query(None),
    dom_level:    Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """
    Resolve the effective access level for a user on a DC anchor or DOM level.
    Returns: {access_level: 'full'|'edit'|'propose'|'view'|'none'}
    """
    level = resolve_member_access(
        db,
        project_id   = project_id,
        user_id      = user_id,
        dc_anchor_id = dc_anchor_id,
        dom_level    = dom_level,
    )
    return {"data": {"access_level": level, "user_id": user_id, "project_id": project_id}}


# ── Pending Update endpoints ──────────────────────────────────────────────────

@router.get("/api/v1/projects/{project_id}/pending-updates")
def list_pending(
    project_id:   int,
    dc_anchor_id: Optional[str] = Query(None),
    status:       str           = Query("pending"),
    proposed_by:  Optional[int] = Query(None),
    limit:        int           = Query(100, ge=1, le=500),
    db: Session = Depends(get_db),
):
    """List pending indicator update requests for a project."""
    updates = list_pending_updates(
        db,
        project_id   = project_id,
        dc_anchor_id = dc_anchor_id,
        status       = status,
        proposed_by  = proposed_by,
        limit        = limit,
    )
    return {"data": updates, "meta": {"total": len(updates), "status": status}}


@router.get("/api/v1/projects/{project_id}/pending-updates/summary")
def pending_summary(project_id: int, db: Session = Depends(get_db),
    current_user = Depends(require_api_user)):
    """Compact pending queue summary for badges/dashboards."""
    summary = get_pending_summary(db, project_id=project_id)
    return {"data": summary}


@router.post("/api/v1/projects/{project_id}/pending-updates")
def create_pending_update(
    project_id: int,
    body:       ProposalRequest,
    db: Session = Depends(get_db),
    current_user = Depends(require_api_user),
):
    """
    Create a pending indicator update (called by propose-level members).
    Does NOT mutate DCStateIndicator — requires Accountable approval.
    """
    pending = propose_indicator_update(
        db,
        project_id     = project_id,
        dc_anchor_id   = body.dc_anchor_id,
        proposed_by    = body.proposed_by,
        dimension      = body.dimension,
        proposed_value = body.proposed_value,
        ppsd_sub       = body.ppsd_sub,
        current_value  = body.current_value,
        rationale      = body.rationale,
        ttl_days       = body.ttl_days,
    )
    db.commit()
    return {"data": {"pending_id": pending.id, "status": pending.status,
                     "expires_at": pending.expires_at.isoformat()}}


@router.post("/api/v1/projects/{project_id}/pending-updates/{pending_id}/approve")
def approve_update(
    project_id: int,
    pending_id: int,
    body:       ReviewRequest,
    db: Session = Depends(get_db),
    current_user = Depends(require_api_user),
):
    """Accountable approves a pending update → DCStateIndicator mutated."""
    try:
        result = approve_pending_update(
            db,
            pending_id  = pending_id,
            project_id  = project_id,
            reviewed_by = body.reviewed_by,
            review_note = body.review_note,
        )
        db.commit()
        return {"data": result}
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))


@router.post("/api/v1/projects/{project_id}/pending-updates/{pending_id}/reject")
def reject_update(
    project_id: int,
    pending_id: int,
    body:       ReviewRequest,
    db: Session = Depends(get_db),
    current_user = Depends(require_api_user),
):
    """Accountable rejects a pending update → no mutation."""
    try:
        result = reject_pending_update(
            db,
            pending_id  = pending_id,
            project_id  = project_id,
            reviewed_by = body.reviewed_by,
            review_note = body.review_note,
        )
        db.commit()
        return {"data": result}
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))


@router.post("/api/v1/projects/{project_id}/pending-updates/expire-stale")
def expire_stale(project_id: int, db: Session = Depends(get_db),
    current_user = Depends(require_api_user)):
    """Batch-expire stale pending updates. Call on schedule or admin action."""
    count = expire_stale_pending(db)
    db.commit()
    return {"data": {"expired": count}}
