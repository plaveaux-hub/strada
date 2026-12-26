"""
re_dispatch_service — Dispatch engine for RE staging rows.

Evaluates REDispatchRule records in priority order and assigns
each REStaging row to the correct analyst (or pool if no match).

Criteria:
    domain    : raw_source_domain contains criterion_value (case-insensitive)
    re_type   : suggested_subtype or source_subtype == criterion_value
    dc_score  : dc_relevance_score >= float(criterion_value)
    origin    : source_origin.startswith(criterion_value)
"""
from __future__ import annotations

from typing import List, Optional
from sqlalchemy.orm import Session

from core.models import REStaging, REDispatchRule


# ── Rule evaluation ───────────────────────────────────────────────────────────

def _matches(row: REStaging, rule: REDispatchRule) -> bool:
    """Return True if row matches rule criterion."""
    ct  = rule.criterion_type
    cv  = (rule.criterion_value or "").strip()

    if ct == "domain":
        domain = (row.raw_source_domain or "").lower()
        return cv.lower() in domain

    if ct == "re_type":
        subtype = row.suggested_subtype or row.source_subtype or ""
        return subtype.lower() == cv.lower()

    if ct == "dc_score":
        try:
            threshold = float(cv)
        except ValueError:
            return False
        return (row.dc_relevance_score or 0.0) >= threshold

    if ct == "origin":
        origin = (row.source_origin or "").lower()
        return origin.startswith(cv.lower())

    return False


def dispatch_batch(
    db: Session,
    *,
    project_id: int,
    staging_ids: Optional[List[int]] = None,
) -> dict:
    """
    Apply active dispatch rules to staged RE rows.

    If staging_ids is provided, only those rows are processed.
    Otherwise all staged rows for the project are processed.

    Returns: {assigned: int, pooled: int}
    """
    rules = (
        db.query(REDispatchRule)
        .filter(
            REDispatchRule.project_id == project_id,
            REDispatchRule.is_active == True,
        )
        .order_by(REDispatchRule.priority.asc())
        .all()
    )

    q = db.query(REStaging).filter(
        REStaging.project_id == project_id,
        REStaging.status == "staged",
    )
    if staging_ids:
        q = q.filter(REStaging.id.in_(staging_ids))
    rows = q.all()

    assigned = 0
    pooled   = 0

    for row in rows:
        matched = False
        for rule in rules:
            if _matches(row, rule):
                row.assigned_to     = rule.assigned_to
                row.assignment_mode = rule.assignment_mode
                matched = True
                assigned += 1
                break
        if not matched:
            row.assigned_to     = None   # unassigned pool
            row.assignment_mode = "exclusive"
            pooled += 1

    db.commit()
    return {"assigned": assigned, "pooled": pooled}


# ── Rule CRUD ─────────────────────────────────────────────────────────────────

def list_rules(db: Session, *, project_id: int) -> List[REDispatchRule]:
    return (
        db.query(REDispatchRule)
        .filter(REDispatchRule.project_id == project_id)
        .order_by(REDispatchRule.priority.asc())
        .all()
    )


def create_rule(
    db: Session,
    *,
    project_id: int,
    rule_name: str,
    priority: int,
    criterion_type: str,
    criterion_value: str,
    assignment_mode: str,
    assigned_to: Optional[int],
    created_by: Optional[int],
) -> REDispatchRule:
    from core.models import RE_DISPATCH_CRITERIA, RE_ASSIGNMENT_MODES
    if criterion_type not in RE_DISPATCH_CRITERIA:
        raise ValueError(f"Invalid criterion_type '{criterion_type}'")
    if assignment_mode not in RE_ASSIGNMENT_MODES:
        raise ValueError(f"Invalid assignment_mode '{assignment_mode}'")

    rule = REDispatchRule(
        project_id      = project_id,
        rule_name       = rule_name,
        priority        = priority,
        criterion_type  = criterion_type,
        criterion_value = criterion_value,
        assignment_mode = assignment_mode,
        assigned_to     = assigned_to,
        created_by      = created_by,
    )
    db.add(rule)
    db.commit()
    db.refresh(rule)
    return rule


def update_rule(
    db: Session,
    *,
    rule_id: int,
    project_id: int,
    **kwargs,
) -> Optional[REDispatchRule]:
    rule = db.query(REDispatchRule).filter(
        REDispatchRule.id == rule_id,
        REDispatchRule.project_id == project_id,
    ).first()
    if not rule:
        return None
    for k, v in kwargs.items():
        if hasattr(rule, k):
            setattr(rule, k, v)
    db.commit()
    db.refresh(rule)
    return rule


def delete_rule(db: Session, *, rule_id: int, project_id: int) -> bool:
    rule = db.query(REDispatchRule).filter(
        REDispatchRule.id == rule_id,
        REDispatchRule.project_id == project_id,
    ).first()
    if not rule:
        return False
    db.delete(rule)
    db.commit()
    return True


def serialize_rule(rule: REDispatchRule) -> dict:
    return {
        "id":               rule.id,
        "rule_name":        rule.rule_name,
        "priority":         rule.priority,
        "criterion_type":   rule.criterion_type,
        "criterion_value":  rule.criterion_value,
        "assignment_mode":  rule.assignment_mode,
        "assigned_to":      rule.assigned_to,
        "assignee_name":    rule.assignee.username if rule.assignee else None,
        "is_active":        rule.is_active,
    }
