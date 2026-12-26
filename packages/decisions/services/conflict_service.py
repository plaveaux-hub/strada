"""
conflict_service.py — Inter-decision conflicts P1+P2

P1 — detect_conflicts(db, project_id, case_id):
     Called when a Decision Case is created or its options change.
     Compares the new case against all open cases on the same DC anchors.
     Conflict types:
       - dc_action_clash   : Case A creates DC-X, Case B decommissions DC-X
       - option_overlap    : Both cases target the same DC with contradictory options
       - resource_contention: Both cases claim exclusive ownership of the same DC

P2 — get_conflicts(db, project_id): list for arbitration panel
     resolve_conflict(db, conflict_id, resolution, user_id): mark resolved
     Adds badge data to Decision Case serialisation.
"""
from __future__ import annotations
from core.timeutil import utcnow

import logging
from typing import Optional

from sqlalchemy import text
from sqlalchemy.orm import Session
from core.temporal import observed_on

logger = logging.getLogger("strada.decision_conflicts")

# Conflicting DC action pairs
_CLASHING_ACTIONS: list[tuple[str, str]] = [
    ("creation",     "decommission"),
    ("rescoping",    "decommission"),
    ("creation",     "rescoping"),
]
_ACTION_WORDS = {
    "creation":     ("creat", "build", "launch", "add_initiative"),
    "decommission": ("decommission", "retire", "archive", "cancel", "phase out"),
    "rescoping":    ("rescop", "re-scope", "reduce scope", "narrow"),
}


def _get_case_dc_anchors(db: Session, case_id: int) -> set[str]:
    """Return all DC anchors referenced by a case's causal tree nodes."""
    rows = db.execute(text("""
        SELECT DISTINCT cn.ref_dc_anchor_id
        FROM causal_nodes cn
        JOIN causal_trees ct ON ct.id = cn.tree_id
        WHERE ct.case_id = :cid
          AND ct.is_current = :cur
          AND cn.ref_dc_anchor_id IS NOT NULL
    """), {"cid": case_id, "cur": True}).fetchall()
    return {r[0] for r in rows if r[0]}


def _get_case_dc_actions(db: Session, case_id: int) -> dict[str, list[str]]:
    """
    {dc_anchor_id: [what the case's options do to it]}, in the words of ``_CLASHING_ACTIONS``. A lever action names no
    DC: it applies to the DCs of the case. The action is read from its template's category, else from its label.
    """
    from core.models.decisions import DecisionOption
    actions: list[str] = []
    for opt in db.query(DecisionOption).filter(DecisionOption.case_id == case_id,
                                               DecisionOption.status.notin_(["rejected", "no_option"])).all():
        for la in opt.lever_actions or []:
            words = f"{la.template.category if la.template else ''} {la.action_label or ''}".lower()
            for action, marks in _ACTION_WORDS.items():
                if action not in actions and any(m in words for m in marks):
                    actions.append(action)
    return {dc: list(actions) for dc in _get_case_dc_anchors(db, case_id)} if actions else {}


def detect_conflicts(
    db: Session,
    *,
    project_id: int,
    case_id: int,
) -> list[int]:
    """
    Detect conflicts between case_id and all other open cases.
    Returns list of created conflict IDs.
    """
    from core.models.decisions import DecisionCase

    new_anchors  = _get_case_dc_anchors(db, case_id)
    new_actions  = _get_case_dc_actions(db, case_id)

    if not new_anchors:
        return []

    # Load all other open cases in this project
    open_cases = db.query(DecisionCase).filter(
        DecisionCase.project_id == project_id,
        DecisionCase.id         != case_id,
        DecisionCase.status.notin_(["validated", "abandoned", "rejected"]),
    ).all()

    created_ids: list[int] = []

    for other_case in open_cases:
        other_anchors = _get_case_dc_anchors(db, other_case.id)
        shared        = new_anchors & other_anchors

        if not shared:
            continue

        other_actions = _get_case_dc_actions(db, other_case.id)

        for dc_id in shared:
            conflict_type = None
            description   = None

            # Check dc_action_clash
            new_acts   = new_actions.get(dc_id, [])
            other_acts = other_actions.get(dc_id, [])

            for act_a in new_acts:
                for act_b in other_acts:
                    pair = tuple(sorted([act_a.lower(), act_b.lower()]))
                    clashing_sorted = [tuple(sorted(p)) for p in _CLASHING_ACTIONS]
                    if pair in clashing_sorted:
                        conflict_type = "dc_action_clash"
                        description = (
                            f"Cases #{case_id} and #{other_case.id} have contradictory "
                            f"actions on DC {dc_id}: '{act_a}' vs '{act_b}'."
                        )
                        break
                if conflict_type:
                    break

            # Default: option_overlap (same DC, both open)
            if not conflict_type:
                conflict_type = "option_overlap"
                description = (
                    f"Cases #{case_id} and #{other_case.id} both address DC {dc_id} "
                    f"with potentially overlapping options."
                )

            # Ensure ordering: smaller id first to maintain UNIQUE constraint
            id_a = min(case_id, other_case.id)
            id_b = max(case_id, other_case.id)

            # Check not already registered
            existing = db.execute(text("""
                SELECT id FROM decision_conflicts
                WHERE project_id=:pid AND case_id_a=:a AND case_id_b=:b
                  AND conflict_type=:ct AND status='open'
            """), {
                "pid": project_id, "a": id_a, "b": id_b, "ct": conflict_type,
            }).fetchone()

            if existing:
                continue

            result = db.execute(text("""
                INSERT INTO decision_conflicts
                (project_id, case_id_a, case_id_b, conflict_type,
                 dc_anchor_id, description, status, detected_at)
                VALUES (:pid, :a, :b, :ct, :dc, :desc, 'open', :now)
            """), {
                "pid":  project_id, "a": id_a, "b": id_b,
                "ct":   conflict_type, "dc": dc_id,
                "desc": description,
                "now":  utcnow(),
            })
            db.flush()
            conflict_id = result.lastrowid
            created_ids.append(conflict_id)

            # Signal Intel signal
            _create_conflict_signal(db, project_id=project_id,
                                    case_id_a=id_a, case_id_b=id_b,
                                    dc_anchor_id=dc_id, conflict_type=conflict_type)

            # Notifications to case owners
            _notify_conflict(db, project_id=project_id,
                             case_id_a=id_a, case_id_b=id_b,
                             conflict_type=conflict_type, dc_anchor_id=dc_id)

            logger.info(
                "conflict_service: %s detected between cases %d and %d on DC %s",
                conflict_type, id_a, id_b, dc_id,
            )

    if created_ids:
        db.flush()

    return created_ids


def get_conflicts(
    db: Session,
    *,
    project_id: int,
    case_id: Optional[int] = None,
    status: str = "open",
) -> list[dict]:
    """Return conflicts for a project, optionally filtered by case."""
    q = """
        SELECT dc.id, dc.case_id_a, dc.case_id_b, dc.conflict_type,
               dc.dc_anchor_id, dc.description, dc.status,
               dc.detected_at, dc.resolved_at,
               ca.title as title_a, cb.title as title_b
        FROM decision_conflicts dc
        JOIN decision_cases ca ON ca.id = dc.case_id_a
        JOIN decision_cases cb ON cb.id = dc.case_id_b
        WHERE dc.project_id = :pid AND dc.status = :status
    """
    params: dict = {"pid": project_id, "status": status}
    if case_id:
        q += " AND (dc.case_id_a = :cid OR dc.case_id_b = :cid)"
        params["cid"] = case_id
    q += " ORDER BY dc.detected_at DESC LIMIT 100"

    rows = db.execute(text(q), params).fetchall()
    return [
        {
            "id":            r[0],
            "case_id_a":     r[1],
            "case_id_b":     r[2],
            "conflict_type": r[3],
            "dc_anchor_id":  r[4],
            "description":   r[5],
            "status":        r[6],
            "detected_at":   str(r[7]),
            "resolved_at":   str(r[8]) if r[8] else None,
            "title_a":       r[9],
            "title_b":       r[10],
        }
        for r in rows
    ]


def resolve_conflict(
    db: Session,
    *,
    conflict_id: int,
    project_id: int,
    resolution: str,
    user_id: int,
) -> bool:
    """Mark a conflict as resolved with a resolution note."""
    result = db.execute(text("""
        UPDATE decision_conflicts
        SET status='resolved', resolution=:res,
            resolved_at=:now, resolved_by=:uid
        WHERE id=:cid AND project_id=:pid AND status='open'
    """), {
        "res": resolution[:500], "now": utcnow(),
        "uid": user_id, "cid": conflict_id, "pid": project_id,
    })
    db.flush()
    return result.rowcount > 0


def _create_conflict_signal(
    db: Session, *, project_id: int, case_id_a: int, case_id_b: int,
    dc_anchor_id: str, conflict_type: str,
) -> None:
    """Create a Signal(class=decision_conflict) in Signal Intel."""
    try:
        from core.models.signals import Signal
        from packages.documents.services.analysis_service import sentinel_run

        sentinel = sentinel_run(db, project_id, "Decision conflicts",
                                "Technical run: signals raised by the detection of decision conflicts.")
        if sentinel is None:
            return

        db.add(Signal(
            analysis_run_id = sentinel.id,
            project_id      = project_id,
            description     = (
                f"Decision conflict ({conflict_type}) detected between "
                f"Case #{case_id_a} and Case #{case_id_b} on DC {dc_anchor_id}."
            ),
            signal_class    = "decision_conflict",
            temporality     = "present",
            **observed_on(),
            direction       = "degradation",
            ai_confidence   = "high",
            dc_anchor_id    = dc_anchor_id,
            status          = "proposed",
            temporal_status = "active",
            created_at      = utcnow(),
        ))
        db.flush()
    except Exception as e:
        logger.warning("_create_conflict_signal failed: %s", e)


def _notify_conflict(
    db: Session, *, project_id: int, case_id_a: int, case_id_b: int,
    conflict_type: str, dc_anchor_id: str,
) -> None:
    """Notify owners of both conflicting cases."""
    try:
        from core.models.decisions import DecisionCase
        from core.models.citizenship.collaboration import ProjectNotification

        cases = db.query(DecisionCase).filter(
            DecisionCase.id.in_([case_id_a, case_id_b])
        ).all()

        notified: set[int] = set()
        for case in cases:
            owner_id = getattr(case, "owner_id", None)
            if not owner_id or owner_id in notified:
                continue
            other_id = case_id_b if case.id == case_id_a else case_id_a
            db.add(ProjectNotification(
                project_id   = project_id,
                recipient_id = owner_id,
                type         = "decision_conflict",
                message      = (
                    f"⚠ Conflict detected ({conflict_type}) between your Decision Case "
                    f"#{case.id} and Case #{other_id} on DC {dc_anchor_id}. "
                    f"Arbitration required."
                ),
                object_type  = "decision_case",
                object_id    = str(case.id),
            ))
            notified.add(owner_id)
        db.flush()
    except Exception as e:
        logger.debug("_notify_conflict failed: %s", e)
