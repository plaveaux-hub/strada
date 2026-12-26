"""
scope_service — GAP-03 Member Scope & Pending Indicator Update (v0.21)

Responsibilities:
    - resolve_member_scope()     : determine effective access level for (user, dc_anchor)
    - grant_scope()              : add/replace a scope row for a member
    - revoke_scope()             : remove a scope row
    - list_member_scopes()       : all scopes for a project member
    - propose_indicator_update() : create PendingIndicatorUpdate (propose-level members)
    - approve_pending_update()   : Accountable approves → mutates DCStateIndicator
    - reject_pending_update()    : Accountable rejects → no mutation
    - expire_stale_pending()     : batch-expire records past TTL (run on schedule)
    - list_pending_updates()     : query pending queue for a project / DC anchor

Design:
    Members without any scope rows → "full" scope (backward compatible).
    Multiple scope rows → UNION (most permissive access_level wins per anchor).
    access_level order: view < propose < edit.
"""
from core.timeutil import utcnow

import logging
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy.orm import Session

from core.models import (
    ProjectMemberScope, PendingIndicatorUpdate,
    MEMBER_ACCESS_LEVELS, ProjectMember,
)

logger = logging.getLogger("strada.scopes")

# Access level rank — higher = more permissive
_LEVEL_RANK = {"view": 1, "propose": 2, "edit": 3, "full": 4}

DEFAULT_TTL_DAYS = 30


# ── Scope resolution ──────────────────────────────────────────────────────────

def resolve_member_access(
    db: Session,
    *,
    project_id: int,
    user_id: int,
    dc_anchor_id: Optional[str] = None,
    dom_level: Optional[str] = None,
) -> str:
    """
    Return the effective access level for a user on a given DC anchor.

    Returns one of: "full", "edit", "propose", "view", "none"

    Resolution rules:
        1. If user has no ProjectMember record → "none"
        2. If user is global admin (role=admin and no scope rows) → "full"
        3. If user has no scope rows for this project → "full" (backward compat)
        4. If user has scope rows:
            - Collect all rows matching the dc_anchor_id (exact match)
            - Collect all rows matching the dom_level ('L1','L2','L3')
            - Collect 'project'-type rows
            - Return the most permissive access_level found
            - If no matching row → "view" (default deny for scoped members)
    """
    # Step 1: check membership
    member = (
        db.query(ProjectMember)
        .filter(
            ProjectMember.project_id == project_id,
            ProjectMember.user_id    == user_id,
        )
        .first()
    )
    if not member:
        return "none"

    # Step 2/3: check scope rows
    all_scopes = (
        db.query(ProjectMemberScope)
        .filter(
            ProjectMemberScope.project_id == project_id,
            ProjectMemberScope.user_id    == user_id,
        )
        .all()
    )

    # No scope rows → full access (backward compat)
    if not all_scopes:
        return "full"

    # Filter to active (not expired) scopes
    active_scopes = [s for s in all_scopes if s.is_active]
    if not active_scopes:
        return "view"  # all scopes expired → most restrictive

    # Find matching scopes for this dc_anchor
    matching: list[ProjectMemberScope] = []

    for scope in active_scopes:
        if scope.scope_type == "project":
            matching.append(scope)
        elif scope.scope_type == "dc_anchor" and dc_anchor_id:
            if scope.scope_value == dc_anchor_id:
                matching.append(scope)
        elif scope.scope_type == "dom_level" and dom_level:
            if scope.scope_value == dom_level:
                matching.append(scope)

    if not matching:
        # Scoped member with no matching scope → default deny
        return "view"

    # Return the most permissive access_level
    best = max(matching, key=lambda s: _LEVEL_RANK.get(s.access_level, 0))
    return best.access_level


def can_edit(
    db: Session,
    *,
    project_id: int,
    user_id: int,
    dc_anchor_id: Optional[str] = None,
    dom_level: Optional[str] = None,
) -> bool:
    """True if user can directly mutate a DC indicator (access_level ≥ edit or full)."""
    level = resolve_member_access(
        db, project_id=project_id, user_id=user_id,
        dc_anchor_id=dc_anchor_id, dom_level=dom_level,
    )
    return _LEVEL_RANK.get(level, 0) >= _LEVEL_RANK["edit"]


def can_propose(
    db: Session,
    *,
    project_id: int,
    user_id: int,
    dc_anchor_id: Optional[str] = None,
    dom_level: Optional[str] = None,
) -> bool:
    """True if user can at minimum propose (access_level ≥ propose)."""
    level = resolve_member_access(
        db, project_id=project_id, user_id=user_id,
        dc_anchor_id=dc_anchor_id, dom_level=dom_level,
    )
    return _LEVEL_RANK.get(level, 0) >= _LEVEL_RANK["propose"]


# ── Scope CRUD ────────────────────────────────────────────────────────────────

def grant_scope(
    db: Session,
    *,
    project_id: int,
    user_id: int,
    scope_type: str,
    scope_value: str,
    access_level: str,
    granted_by: int,
    valid_until: Optional[datetime] = None,
    notes: Optional[str] = None,
) -> ProjectMemberScope:
    """
    Add or replace a scope row for a project member.

    If a row with the same (project_id, user_id, scope_type, scope_value)
    already exists, its access_level and metadata are updated.
    """
    if scope_type not in ("dc_anchor", "dom_level", "project"):
        raise ValueError(f"Invalid scope_type: {scope_type}")
    if access_level not in MEMBER_ACCESS_LEVELS:
        raise ValueError(f"Invalid access_level: {access_level}")

    existing = (
        db.query(ProjectMemberScope)
        .filter(
            ProjectMemberScope.project_id  == project_id,
            ProjectMemberScope.user_id     == user_id,
            ProjectMemberScope.scope_type  == scope_type,
            ProjectMemberScope.scope_value == scope_value,
        )
        .first()
    )

    if existing:
        existing.access_level = access_level
        existing.granted_by   = granted_by
        existing.granted_at   = utcnow()
        existing.valid_until  = valid_until
        existing.notes        = notes
        db.flush()
        logger.info(
            "Scope updated: project=%d user=%d %s=%s level=%s",
            project_id, user_id, scope_type, scope_value, access_level,
        )
        return existing

    scope = ProjectMemberScope(
        project_id   = project_id,
        user_id      = user_id,
        scope_type   = scope_type,
        scope_value  = scope_value,
        access_level = access_level,
        granted_by   = granted_by,
        valid_until  = valid_until,
        notes        = notes,
    )
    db.add(scope)
    db.flush()
    logger.info(
        "Scope granted: project=%d user=%d %s=%s level=%s",
        project_id, user_id, scope_type, scope_value, access_level,
    )
    return scope


def revoke_scope(
    db: Session,
    *,
    scope_id: int,
    project_id: int,
) -> bool:
    """Delete a scope row. Returns True if deleted, False if not found."""
    scope = (
        db.query(ProjectMemberScope)
        .filter(
            ProjectMemberScope.id         == scope_id,
            ProjectMemberScope.project_id == project_id,
        )
        .first()
    )
    if not scope:
        return False
    db.delete(scope)
    db.flush()
    return True


def list_member_scopes(
    db: Session,
    *,
    project_id: int,
    user_id: int,
) -> list[dict]:
    """Return all scope rows for a project member."""
    scopes = (
        db.query(ProjectMemberScope)
        .filter(
            ProjectMemberScope.project_id == project_id,
            ProjectMemberScope.user_id    == user_id,
        )
        .order_by(ProjectMemberScope.granted_at.desc())
        .all()
    )
    return [_scope_to_dict(s) for s in scopes]


# ── Pending Indicator Updates ─────────────────────────────────────────────────

def propose_indicator_update(
    db: Session,
    *,
    project_id: int,
    dc_anchor_id: str,
    proposed_by: int,
    dimension: str,
    proposed_value: str,
    ppsd_sub: Optional[str] = None,
    current_value: Optional[str] = None,
    rationale: Optional[str] = None,
    ttl_days: int = DEFAULT_TTL_DAYS,
) -> PendingIndicatorUpdate:
    """
    Create a PendingIndicatorUpdate — called when a propose-level member
    attempts to update a DC indicator. No DCStateIndicator is mutated yet.

    The Accountable party must then approve or reject via this service.
    """
    expires_at = utcnow() + timedelta(days=ttl_days)

    pending = PendingIndicatorUpdate(
        project_id     = project_id,
        dc_anchor_id   = dc_anchor_id,
        proposed_by    = proposed_by,
        dimension      = dimension,
        ppsd_sub       = ppsd_sub,
        proposed_value = proposed_value,
        current_value  = current_value,
        rationale      = rationale,
        expires_at     = expires_at,
        status         = "pending",
    )
    db.add(pending)
    db.flush()
    logger.info(
        "PendingIndicatorUpdate created: dc=%s dim=%s proposed=%s by user=%d",
        dc_anchor_id, dimension, proposed_value, proposed_by,
    )
    return pending


def approve_pending_update(
    db: Session,
    *,
    pending_id: int,
    project_id: int,
    reviewed_by: int,
    review_note: Optional[str] = None,
) -> dict:
    """
    Accountable approves a pending update → mutates DCStateIndicator.

    Returns dict with {pending_id, status, indicator_id}.
    Raises ValueError if not found, already decided, or expired.
    """
    pending = _get_pending(db, pending_id=pending_id, project_id=project_id)

    if pending.status != "pending":
        raise ValueError(f"Cannot approve: status is already '{pending.status}'")
    if pending.is_expired:
        pending.status = "expired"
        db.flush()
        raise ValueError("Cannot approve: update request has expired")

    # Apply the mutation via dc_dashboard state_service
    from packages.dc_dashboard.services.state_service import update_dc_state
    indicator = update_dc_state(
        db,
        project_id   = pending.project_id,
        dc_anchor_id = pending.dc_anchor_id,
        dimension    = pending.dimension,
        ppsd_sub     = pending.ppsd_sub,
        new_value    = pending.proposed_value,
        changed_by   = f"pending:{pending.proposed_by}→approved:{reviewed_by}",
        analyst_note = "Approved update request" + (f": {review_note}" if review_note else ""),
    )

    pending.status               = "approved"
    pending.reviewed_by          = reviewed_by
    pending.reviewed_at          = utcnow()
    pending.review_note          = review_note
    pending.applied_indicator_id = indicator.get("id") if indicator else None
    db.flush()

    logger.info(
        "PendingIndicatorUpdate #%d approved by user=%d for dc=%s",
        pending_id, reviewed_by, pending.dc_anchor_id,
    )
    return {
        "pending_id":   pending.id,
        "status":       pending.status,
        "indicator_id": pending.applied_indicator_id,
        "dc_anchor_id": pending.dc_anchor_id,
    }


def reject_pending_update(
    db: Session,
    *,
    pending_id: int,
    project_id: int,
    reviewed_by: int,
    review_note: Optional[str] = None,
) -> dict:
    """
    Accountable rejects a pending update → no mutation to DCStateIndicator.
    """
    pending = _get_pending(db, pending_id=pending_id, project_id=project_id)

    if pending.status != "pending":
        raise ValueError(f"Cannot reject: status is already '{pending.status}'")

    pending.status      = "rejected"
    pending.reviewed_by = reviewed_by
    pending.reviewed_at = utcnow()
    pending.review_note = review_note
    db.flush()

    logger.info(
        "PendingIndicatorUpdate #%d rejected by user=%d",
        pending_id, reviewed_by,
    )
    return {"pending_id": pending.id, "status": pending.status}


def list_pending_updates(
    db: Session,
    *,
    project_id: int,
    dc_anchor_id: Optional[str] = None,
    status: str = "pending",
    proposed_by: Optional[int] = None,
    limit: int = 100,
) -> list[dict]:
    """Return pending updates for a project, optionally filtered."""
    q = (
        db.query(PendingIndicatorUpdate)
        .filter(
            PendingIndicatorUpdate.project_id == project_id,
            PendingIndicatorUpdate.status     == status,
        )
        .order_by(PendingIndicatorUpdate.proposed_at.desc())
    )
    if dc_anchor_id:
        q = q.filter(PendingIndicatorUpdate.dc_anchor_id == dc_anchor_id)
    if proposed_by:
        q = q.filter(PendingIndicatorUpdate.proposed_by == proposed_by)

    return [_pending_to_dict(p) for p in q.limit(limit).all()]


def get_pending_summary(
    db: Session,
    *,
    project_id: int,
) -> dict:
    """Compact pending queue summary for badges/dashboards."""
    all_pending = (
        db.query(PendingIndicatorUpdate)
        .filter(
            PendingIndicatorUpdate.project_id == project_id,
            PendingIndicatorUpdate.status     == "pending",
        )
        .all()
    )
    by_anchor: dict[str, int] = {}
    for p in all_pending:
        by_anchor[p.dc_anchor_id] = by_anchor.get(p.dc_anchor_id, 0) + 1

    return {
        "total_pending": len(all_pending),
        "by_anchor":     by_anchor,
    }


def expire_stale_pending(db: Session) -> int:
    """
    Mark expired pending updates as 'expired'.
    Intended to run on a schedule or at startup.
    Returns count of records expired.
    """
    now = utcnow()
    stale = (
        db.query(PendingIndicatorUpdate)
        .filter(
            PendingIndicatorUpdate.status     == "pending",
            PendingIndicatorUpdate.expires_at <= now,
        )
        .all()
    )
    for p in stale:
        p.status = "expired"
    db.flush()
    if stale:
        logger.info("Expired %d stale PendingIndicatorUpdate records", len(stale))
    return len(stale)


# ── Private helpers ───────────────────────────────────────────────────────────

def _get_pending(
    db: Session,
    *,
    pending_id: int,
    project_id: int,
) -> PendingIndicatorUpdate:
    pending = (
        db.query(PendingIndicatorUpdate)
        .filter(
            PendingIndicatorUpdate.id         == pending_id,
            PendingIndicatorUpdate.project_id == project_id,
        )
        .first()
    )
    if not pending:
        raise ValueError(f"PendingIndicatorUpdate #{pending_id} not found")
    return pending


def _scope_to_dict(s: ProjectMemberScope) -> dict:
    return {
        "id":           s.id,
        "project_id":   s.project_id,
        "user_id":      s.user_id,
        "scope_type":   s.scope_type,
        "scope_value":  s.scope_value,
        "access_level": s.access_level,
        "granted_by":   s.granted_by,
        "granted_at":   s.granted_at.isoformat() if s.granted_at else None,
        "valid_until":  s.valid_until.isoformat() if s.valid_until else None,
        "is_active":    s.is_active,
        "notes":        s.notes,
    }


def _pending_to_dict(p: PendingIndicatorUpdate) -> dict:
    return {
        "id":                    p.id,
        "project_id":            p.project_id,
        "dc_anchor_id":          p.dc_anchor_id,
        "proposed_by":           p.proposed_by,
        "proposed_at":           p.proposed_at.isoformat() if p.proposed_at else None,
        "dimension":             p.dimension,
        "ppsd_sub":              p.ppsd_sub,
        "proposed_value":        p.proposed_value,
        "current_value":         p.current_value,
        "rationale":             p.rationale,
        "status":                p.status,
        "reviewed_by":           p.reviewed_by,
        "reviewed_at":           p.reviewed_at.isoformat() if p.reviewed_at else None,
        "review_note":           p.review_note,
        "applied_indicator_id":  p.applied_indicator_id,
        "expires_at":            p.expires_at.isoformat() if p.expires_at else None,
        "is_expired":            p.is_expired,
    }
