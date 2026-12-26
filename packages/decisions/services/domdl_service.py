"""
domdl_service.py — DOM-DL Decision Layer: 5 principles operationalised

P1 — HITL: record_hitl_validation(), check_hitl_required()
P2 — Artefact Utility: check_artefact_utility(), warn_orphan_decisions()
P3 — Satisficing: filter_options_by_threshold(), mark_suboptimal_options()
P4 — Contingency of Means: score_contingency(), flag_external_dependencies()
P5 — Preferential Reversibility: sort_options_by_reversibility(), flag_irreversible()

All functions are non-blocking — they enrich and warn, never block the workflow.
The CDO retains full sovereignty over all decisions (HITL Principle 1).
"""
from __future__ import annotations
from core.timeutil import utcnow

import logging
from datetime import timedelta
from typing import Optional

from sqlalchemy.orm import Session
from core.ai_json import safe_json_field

logger = logging.getLogger("strada.domdl")

# Thresholds
_IRREVERSIBLE_THRESHOLD    = 0.30   # reversibility_score below this → flag
_HIGH_CONTINGENCY_THRESHOLD= 0.70   # contingency_score above this → warn
_ORPHAN_DAYS               = 30     # days without downstream action → artefact utility warning


# ── P1: HITL ──────────────────────────────────────────────────────────────────

def _without(flags: list, prefix: str) -> list:
    """The flags without an earlier one of the same kind: its figure may have changed."""
    return [f for f in flags if not str(f).startswith(prefix)]


def record_hitl_validation(
    db: Session,
    *,
    case_id: int,
    project_id: int,
    user_id: int,
) -> bool:
    """
    Record explicit human validation of a decision.
    Called from select_option (triage.py) — the act of selecting an option
    constitutes the HITL validation.
    """
    try:
        from core.models.decisions import DecisionCase
        case = db.query(DecisionCase).filter(
            DecisionCase.id == case_id,
            DecisionCase.project_id == project_id,
        ).first()
        if not case:
            return False
        case.hitl_validated_by = user_id
        case.hitl_validated_at = utcnow()
        db.flush()
        logger.info("domdl P1: HITL validation recorded for case %d by user %d",
                    case_id, user_id)
        return True
    except Exception as e:
        logger.warning("domdl P1 failed: %s", e)
        return False


def check_hitl_audit(db: Session, project_id: int) -> list[dict]:
    """
    Return cases that reached 'validated' status without a HITL validation record.
    Used by the admin compliance dashboard.
    """
    try:
        from core.models.decisions import DecisionCase
        cases = db.query(DecisionCase).filter(
            DecisionCase.project_id        == project_id,
            DecisionCase.status            == "validated",
            DecisionCase.hitl_validated_by == None,   # noqa: E711
        ).all()
        return [{"case_id": c.id, "title": c.title,
                 "validated_at": str(c.status_changed_at)} for c in cases]
    except Exception:
        return []


# ── P2: Artefact Utility ─────────────────────────────────────────────────────

def check_artefact_utility(
    db: Session,
    *,
    project_id: int,
    case_id: int,
) -> dict:
    """
    Check if a validated decision has generated a downstream action.
    Returns {has_action: bool, days_since_validation: int, warning: str|None}
    """
    try:
        from core.models.decisions import DecisionCase
        case = db.query(DecisionCase).filter(
            DecisionCase.id == case_id,
            DecisionCase.project_id == project_id,
        ).first()
        if not case or case.status != "validated":
            return {"has_action": None, "warning": None}

        has_action = case.downstream_action_id is not None
        days = 0
        if case.status_changed_at:
            days = (utcnow() - case.status_changed_at).days

        warning = None
        if not has_action and days >= _ORPHAN_DAYS:
            warning = (
                f"Decision Case #{case_id} was validated {days} days ago "
                f"but has no downstream execution action. "
                f"Per DOM Principle 2 (Artefact Utility), validated decisions "
                f"must produce a traceable consequence."
            )
        return {
            "has_action":            has_action,
            "days_since_validation": days,
            "warning":               warning,
        }
    except Exception as e:
        logger.debug("domdl P2 check failed: %s", e)
        return {"has_action": None, "warning": None}


def warn_orphan_decisions(db: Session, project_id: int) -> list[dict]:
    """Return all validated cases without downstream action older than threshold."""
    from core.models.decisions import DecisionCase
    cutoff = utcnow() - timedelta(days=_ORPHAN_DAYS)
    try:
        cases = db.query(DecisionCase).filter(
            DecisionCase.project_id        == project_id,
            DecisionCase.status            == "validated",
            DecisionCase.downstream_action_id == None,   # noqa: E711
            DecisionCase.status_changed_at <= cutoff,
        ).all()
        return [{"case_id": c.id, "title": c.title,
                 "days": (utcnow() - c.status_changed_at).days
                 if c.status_changed_at else 0} for c in cases]
    except Exception:
        return []


# ── P3: Satisficing over Optimizing ──────────────────────────────────────────

def mark_suboptimal_options(
    db: Session,
    *,
    case_id: int,
    project_id: int,
    threshold: Optional[float] = None,
) -> int:
    """
    Mark options below the satisficing threshold as sub-optimal.
    Uses case.satisficing_threshold if set, otherwise falls back to threshold param.
    Returns number of options flagged.
    """
    try:
        from core.models.decisions import DecisionCase, DecisionOption
        import json

        case = db.query(DecisionCase).filter(
            DecisionCase.id == case_id,
            DecisionCase.project_id == project_id,
        ).first()
        if not case:
            return 0

        effective_threshold = threshold or case.satisficing_threshold
        if effective_threshold is None:
            return 0

        options = db.query(DecisionOption).filter(
            DecisionOption.case_id == case_id,
            DecisionOption.status.notin_(["rejected", "no_option"]),
        ).all()

        flagged = 0
        for opt in options:
            # Satisficing score = the weakest of the option's own sufficiency
            # dimensions (usability, feasibility, reversibility). ΔP is a cost
            # ratio, not a score, and must not be used here.
            dims = [
                getattr(opt.usability, "total_score", None) if opt.usability else None,
                getattr(opt.feasibility, "total_score", None) if opt.feasibility else None,
                opt.reversibility_score,
            ]
            dims = [d for d in dims if d is not None]
            if not dims:
                continue
            score = min(dims)
            if score < effective_threshold:
                existing_flags = safe_json_field(opt.conflict_flags, default=[])
                flag = f"sub_optimal:{effective_threshold:.2f}"
                if flag not in existing_flags:
                    opt.conflict_flags = json.dumps(_without(existing_flags, "sub_optimal:") + [flag])
                    flagged += 1

        if flagged:
            db.flush()
        return flagged
    except Exception as e:
        logger.debug("domdl P3 failed: %s", e)
        return 0


# ── P4: Contingency of Means ──────────────────────────────────────────────────

def flag_external_dependencies(
    db: Session,
    *,
    case_id: int,
    project_id: int,
) -> list[dict]:
    """
    Identify options with high contingency (depend heavily on external means).
    Returns list of flagged options with warning messages.
    """
    try:
        from core.models.decisions import DecisionOption
        import json

        options = db.query(DecisionOption).filter(
            DecisionOption.case_id == case_id,
            DecisionOption.contingency_score >= _HIGH_CONTINGENCY_THRESHOLD,
            DecisionOption.status.notin_(["rejected", "no_option"]),
        ).all()

        flagged = []
        for opt in options:
            existing = _without(safe_json_field(opt.conflict_flags, default=[]), "high_contingency:")
            flag = f"high_contingency:{opt.contingency_score:.2f}"
            if flag not in existing:
                existing.append(flag)
                opt.conflict_flags = json.dumps(existing)
            flagged.append({
                "option_id":        opt.id,
                "title":            opt.title,
                "contingency_score": opt.contingency_score,
                "warning": (
                    f"Option '{opt.title}' has high external dependency "
                    f"(contingency={opt.contingency_score:.0%}). "
                    f"Per DOM Principle 4 (Contingency of Means), execution "
                    f"risk may be underestimated."
                ),
            })
        if flagged:
            db.flush()
        return flagged
    except Exception as e:
        logger.debug("domdl P4 failed: %s", e)
        return []


# ── P5: Preferential Reversibility ───────────────────────────────────────────

def sort_options_by_reversibility(options: list) -> list:
    """
    Sort options: reversible first (higher score = more reversible).
    Preserves original order among options with same score.
    Non-blocking — returns sorted list without DB write.
    """
    return sorted(
        options,
        key=lambda o: 0.5 if getattr(o, "reversibility_score", None) is None else o.reversibility_score,
        reverse=True,   # higher reversibility first
    )


def flag_irreversible_options(
    db: Session,
    *,
    case_id: int,
    project_id: int,
) -> list[dict]:
    """
    Identify options with low reversibility_score (< threshold).
    Flags them and checks that reversibility_justification is provided.
    Returns list of issues.
    """
    try:
        from core.models.decisions import DecisionOption
        import json

        options = db.query(DecisionOption).filter(
            DecisionOption.case_id == case_id,
            DecisionOption.reversibility_score <= _IRREVERSIBLE_THRESHOLD,
            DecisionOption.reversibility_score.isnot(None),
            DecisionOption.status.notin_(["rejected", "no_option"]),
        ).all()

        issues = []
        for opt in options:
            existing = _without(safe_json_field(opt.conflict_flags, default=[]), "low_reversibility:")
            flag = f"low_reversibility:{opt.reversibility_score:.2f}"
            if flag not in existing:
                existing.append(flag)
                opt.conflict_flags = json.dumps(existing)

            missing_justification = not (opt.reversibility_justification or "").strip()
            issues.append({
                "option_id":          opt.id,
                "title":              opt.title,
                "reversibility_score": opt.reversibility_score,
                "justification_missing": missing_justification,
                "warning": (
                    f"Option '{opt.title}' is largely irreversible "
                    f"(score={opt.reversibility_score:.0%})"
                    + (" — justification required." if missing_justification else ".")
                ),
            })
        if options:
            db.flush()
        return issues
    except Exception as e:
        logger.debug("domdl P5 failed: %s", e)
        return []


def run_domdl_checks(
    db: Session,
    *,
    case_id: int,
    project_id: int,
) -> dict:
    """
    Run all 5 DOM-DL checks on a case and return consolidated results.
    Called from the Decision Case detail page load.
    """
    return {
        "p1_hitl":       check_hitl_audit(db, project_id),
        "p2_utility":    check_artefact_utility(db, project_id=project_id, case_id=case_id),
        "p3_satisficing": mark_suboptimal_options(db, case_id=case_id, project_id=project_id),
        "p4_contingency": flag_external_dependencies(db, case_id=case_id, project_id=project_id),
        "p5_reversibility": flag_irreversible_options(db, case_id=case_id, project_id=project_id),
    }
