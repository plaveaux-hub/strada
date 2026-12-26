"""
re_milestone_service — major milestones of a Realization (m114).

A milestone has a name, a kind (start, gate, delivery, go-live, other) and a date written as the human wrote it:
a day (2026-03-15), a month (2026-03), a quarter (2026-Q3) or a year (2026). The date used for arithmetic is the
last day of that period, except for a day, which is kept as is.

Baseline: when the Realization is approved, every milestone's planned date is frozen as its baseline; a milestone
added later to an approved Realization gets its baseline at creation. After that, a new date moves the planned date
only, so the slippage of a milestone stays measurable, as for the plan itself.

Status: planned, achieved (an actual date is recorded), missed (recorded by the analyst), cancelled.
"Overdue" (planned date passed, not achieved) is derived on reading, never stored.
"""
from __future__ import annotations

import re
from datetime import date
from typing import Optional

from sqlalchemy.orm import Session

from core.models import ProjectNode, REMilestone, RE_MILESTONE_KINDS, RE_MILESTONE_STATUSES
from core.timeutil import utcnow
from packages.matrices.services import re_plan_service as rps


def parse_date(label: Optional[str]) -> tuple:
    """(normalised label, date) — a day is kept, a month/quarter/year gives the last day of the period."""
    s = (label or "").strip()
    if not s:
        return None, None
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        try:
            return s, date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            pass
    g = rps.label_grain(s)
    if not g:
        raise ValueError(f"'{s}' is not a readable date (2026-03-15, 2026-03, 2026-Q3 or 2026).")
    grain, norm = g
    return norm, rps.parse_period(norm, grain, end=True)


def _re(db: Session, project_id: int, re_node_id: int) -> ProjectNode:
    node = db.query(ProjectNode).filter(ProjectNode.id == re_node_id, ProjectNode.project_id == project_id).first()
    if node is None or node.level != "realization":
        raise LookupError("Realization not found in this project.")
    return node


def _approved(db: Session, project_id: int, re_node_id: int) -> bool:
    plan = rps.get_plan(db, project_id=project_id, re_node_id=re_node_id)
    return bool(plan and plan.approved_at)


def _check(kind: Optional[str], status: Optional[str]) -> None:
    if kind is not None and kind not in RE_MILESTONE_KINDS:
        raise ValueError(f"Invalid milestone kind. Allowed: {', '.join(RE_MILESTONE_KINDS)}.")
    if status is not None and status not in RE_MILESTONE_STATUSES:
        raise ValueError(f"Invalid milestone status. Allowed: {', '.join(RE_MILESTONE_STATUSES)}.")


def add(db: Session, *, project_id: int, re_node_id: int, name: str, kind: str = "other",
        date_label: Optional[str] = None, note: Optional[str] = None, user_id: Optional[int] = None) -> REMilestone:
    _re(db, project_id, re_node_id)
    name = (name or "").strip()
    if not name:
        raise ValueError("A milestone needs a name.")
    _check(kind, None)
    label, d = parse_date(date_label)
    row = REMilestone(project_id=project_id, re_node_id=re_node_id, name=name[:200], kind=kind, date_label=label,
                      planned_date=d, note=(note or "").strip()[:300] or None, created_by=user_id, updated_by=user_id)
    if d and _approved(db, project_id, re_node_id):
        row.baseline_date = d
    db.add(row)
    db.commit()
    return row


def get(db: Session, project_id: int, milestone_id: int) -> REMilestone:
    row = db.query(REMilestone).filter(REMilestone.id == milestone_id, REMilestone.project_id == project_id).first()
    if row is None:
        raise LookupError("Milestone not found.")
    return row


def update(db: Session, *, project_id: int, milestone_id: int, user_id: Optional[int] = None, **fields) -> REMilestone:
    row = get(db, project_id, milestone_id)
    _check(fields.get("kind"), fields.get("status"))
    if fields.get("name") is not None:
        if not fields["name"].strip():
            raise ValueError("A milestone needs a name.")
        row.name = fields["name"].strip()[:200]
    if fields.get("kind") is not None:
        row.kind = fields["kind"]
    if "date_label" in fields:
        row.date_label, row.planned_date = parse_date(fields["date_label"])
        if row.planned_date and row.baseline_date is None and _approved(db, project_id, row.re_node_id):
            row.baseline_date = row.planned_date
    if "note" in fields:
        row.note = (fields["note"] or "").strip()[:300] or None
    if "actual_date" in fields:
        row.actual_date = parse_date(fields["actual_date"])[1] if fields["actual_date"] else None
        if row.actual_date and not fields.get("status"):
            row.status = "achieved"
    if fields.get("status") is not None:
        if fields["status"] == "achieved" and row.actual_date is None:
            row.actual_date = date.today()
        if fields["status"] != "achieved" and "actual_date" not in fields:
            row.actual_date = None
        row.status = fields["status"]
    row.updated_by, row.updated_at = user_id, utcnow()
    db.commit()
    return row


def delete(db: Session, *, project_id: int, milestone_id: int) -> bool:
    row = get(db, project_id, milestone_id)
    db.delete(row)
    db.commit()
    return True


def freeze_baseline(db: Session, *, project_id: int, re_node_id: int) -> int:
    """Called at approval of the Realization (no commit: the transition commits)."""
    n = 0
    for row in db.query(REMilestone).filter(REMilestone.project_id == project_id,
                                            REMilestone.re_node_id == re_node_id):
        if row.baseline_date is None and row.planned_date:
            row.baseline_date = row.planned_date
            n += 1
    return n


def serialize(row: REMilestone, today: Optional[date] = None) -> dict:
    today = today or date.today()
    slip = (row.planned_date - row.baseline_date).days if row.planned_date and row.baseline_date else None
    overdue = row.status == "planned" and row.planned_date is not None and row.planned_date < today
    return {"id": row.id, "re_node_id": row.re_node_id, "name": row.name, "kind": row.kind,
            "date_label": row.date_label, "date": row.planned_date.isoformat() if row.planned_date else None,
            "baseline": row.baseline_date.isoformat() if row.baseline_date else None,
            "actual": row.actual_date.isoformat() if row.actual_date else None,
            "status": row.status, "overdue": overdue, "slip_days": slip, "note": row.note}


def list_for(db: Session, *, project_id: int, re_node_id: Optional[int] = None, today: Optional[date] = None) -> list:
    q = db.query(REMilestone).filter(REMilestone.project_id == project_id)
    if re_node_id is not None:
        q = q.filter(REMilestone.re_node_id == re_node_id)
    rows = q.all()
    rows.sort(key=lambda r: (r.re_node_id, r.planned_date or date.max, r.id))
    return [serialize(r, today) for r in rows]


def by_realization(db: Session, project_id: int, today: Optional[date] = None) -> dict:
    out: dict = {}
    for m in list_for(db, project_id=project_id, today=today):
        out.setdefault(m["re_node_id"], []).append(m)
    return out
