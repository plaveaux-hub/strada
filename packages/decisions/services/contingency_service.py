"""Contingency of Means (DOM-DL principle 4): what an option leans on, and what happens when it is lost.

A critical resource is a line of option.critical_resources: {type, label, quantity, substitute, stakeholder_id,
re_node_id, lost, lost_on, lost_why}. Losing one weakens the feasibility criterion of its type; with a substitute it
weakens nothing. contingency_score = share of the resources whose loss, alone, makes the option insufficient.
"""
from __future__ import annotations

import json
import logging

from sqlalchemy.orm import Session

from core.ai_json import safe_json_field
from core.timeutil import utcnow

logger = logging.getLogger("strada.decisions.contingency")

# What each kind of resource holds up in the feasibility (§5.3)
RESOURCE_TYPES = {
    "people": "skill_prerequisites_met", "data": "data_prerequisites_met", "budget": "budget_available",
    "system": "dependencies_bound", "supplier": "dependencies_bound", "capacity": "effort_absorbable",
}
LIVE_CASES = ("options_ready", "validated", "executing", "monitoring")


def criterion_of(resource: dict) -> str:
    return RESOURCE_TYPES.get(str(resource.get("type") or "").lower(), "effort_absorbable")


def resources(option) -> list:
    rows = safe_json_field(option.critical_resources, default=[], expect_type=list) if option.critical_resources else []
    return [r for r in rows if isinstance(r, dict)]


def save_resources(option, rows: list) -> None:
    out = []
    for r in rows:
        label = str(r.get("label") or "").strip()
        if not label:
            continue
        kind = str(r.get("type") or "people").lower()
        if kind not in RESOURCE_TYPES:
            raise ValueError(f"Unknown resource type '{kind}'")
        out.append({**r, "type": kind, "label": label[:200],
                    "substitute": str(r.get("substitute") or "").strip()[:200] or None})
    option.critical_resources = json.dumps(out, ensure_ascii=False)
    option.updated_at = utcnow()


def _weakened(value, rows: list, criterion: str, lost: list):
    """The criterion once `lost` are gone: each resource of its kind carries an equal part of it."""
    same = [r for r in rows if criterion_of(r) == criterion]
    gone = [r for r in lost if criterion_of(r) == criterion and not r.get("substitute")]
    if not gone or not same:
        return value
    return round((1.0 if value is None else value) * (1 - len(gone) / len(same)), 3)


def apply_losses(option, evaluation: dict) -> None:
    """Take the resources declared lost out of an evaluation (called by evaluation_service.evaluate)."""
    rows = resources(option)
    lost = [r for r in rows if r.get("lost")]
    for criterion in {criterion_of(r) for r in lost}:
        entry = evaluation.get(criterion) or {}
        value = _weakened(entry.get("value"), rows, criterion, lost)
        if value != entry.get("value"):
            names = ", ".join(r["label"] for r in lost if criterion_of(r) == criterion and not r.get("substitute"))
            before = "; ".join(x for x in (entry.get("evidence"), f"lost: {names}") if x)
            evaluation[criterion] = {**entry, "value": value, "evidence": before, "basis": "derived"}


def score(db: Session, option) -> None:
    """Write option.contingency_score; None while nobody listed what the option leans on."""
    from packages.decisions.services import evaluation_service as ev
    from packages.decisions.services.euf_service import _load_thresholds, _weighted_score, criteria_below_eliminatory
    rows = [r for r in resources(option) if not r.get("lost")]
    if not rows:
        option.contingency_score = None
        return
    thr = _load_thresholds(db, "default")
    now = {c: (ev.of(option).get(c) or {}).get("value") for c in ev.FEASIBILITY}
    fatal = 0
    for r in rows:
        criterion = criterion_of(r)
        after = {**now, criterion: _weakened(now[criterion], rows, criterion, [r])}
        total, _ = _weighted_score(after, thr["feasibility_weights"])
        if criteria_below_eliminatory(after, thr.get("feasibility_eliminatory", 0.15),
                                      thr.get("feasibility_eliminatory_by_criterion")) \
                or total < thr["feasibility_threshold"]:
            fatal += 1
    option.contingency_score = round(fatal / len(rows), 3)


def lose(db: Session, option, index: int, why: str, user_id, by: str = "system") -> dict:
    """Declare a critical resource lost: evaluate the option again, record a contextual drift, warn the people of the
    case, and reopen the case when the option it approved no longer holds. The caller commits."""
    rows = resources(option)
    if not 0 <= index < len(rows):
        raise ValueError("Unknown resource")
    row = rows[index]
    if row.get("lost"):
        raise ValueError("This resource is already declared lost")
    if not (why or "").strip():
        raise ValueError("Say what happened to the resource")
    row.update(lost=True, lost_on=utcnow().date().isoformat(), lost_why=why.strip()[:500])
    option.critical_resources = json.dumps(rows, ensure_ascii=False)
    return _after_change(db, option, user_id, by, f"Resource lost: {row['label']} — {row['lost_why']}", row["label"])


def restore(db: Session, option, index: int, user_id) -> None:
    """The resource is available again (or was declared lost by mistake). The caller commits."""
    from packages.decisions.services.evaluation_service import rerun_case
    rows = resources(option)
    if not 0 <= index < len(rows) or not rows[index].get("lost"):
        raise ValueError("Unknown resource")
    for key in ("lost", "lost_on", "lost_why"):
        rows[index].pop(key, None)
    option.critical_resources = json.dumps(rows, ensure_ascii=False)
    db.flush()
    rerun_case(db, option.case_id, user_id)


def _after_change(db: Session, option, user_id, by: str, text: str, label: str) -> dict:
    from core.auth import notify_project
    from core.models import ConsequenceProjection, ProjectMember
    from packages.decisions.services.consequence_service import raise_drift, reopen_case
    from packages.decisions.services.evaluation_service import rerun_case
    from packages.decisions.services.selection_service import is_sufficient, refresh_no_option
    case, chosen = option.case, option.status == "selected"
    db.flush()
    rerun_case(db, case.id, user_id)
    viable, sufficient = option.status in ("feasible", "selected"), is_sufficient(db, option)
    reopened = False
    if chosen:
        proj = db.query(ConsequenceProjection).filter(ConsequenceProjection.case_id == case.id).first()
        if proj and proj.is_active:
            raise_drift(db, proj, "contextual", "high" if not viable else "medium", "resource_consumption", label,
                        text + ("." if viable else ". The option is no longer feasible."), by=by)
        if not viable:
            reopened = reopen_case(db, case)
        refresh_no_option(db, case)
        cdos = [u for (u,) in db.query(ProjectMember.user_id).filter(
            ProjectMember.project_id == case.project_id, ProjectMember.is_cdo.is_(True))]
        notify_project(db, project_id=case.project_id, sender_id=None, type="drift_detected",
                       recipient_ids=sorted({u for u in (case.owner_id, case.created_by, case.hitl_validated_by, *cdos)
                                             if u}),
                       object_type="decision_case", object_id=str(case.id),
                       message=f"Decision Case #{case.id}: {text}"[:500]
                       + (" — the option no longer holds, the case is open again." if reopened else ""))
    return {"viable": viable, "sufficient": sufficient, "reopened": reopened}


def sweep(db: Session) -> int:
    """Losses STRADA can see by itself on the chosen options: a person who left, a realization stopped."""
    from core.models import DecisionCase, DecisionOption, ProjectNode, REPlan, Stakeholder
    n = 0
    for option in db.query(DecisionOption).join(DecisionCase, DecisionCase.id == DecisionOption.case_id).filter(
            DecisionOption.status == "selected", DecisionCase.status.in_(LIVE_CASES)).all():
        for i, r in enumerate(resources(option)):
            if r.get("lost"):
                continue
            person = db.get(Stakeholder, r["stakeholder_id"]) if r.get("stakeholder_id") else None
            plan = db.query(REPlan).filter(REPlan.re_node_id == r["re_node_id"]).first() if r.get("re_node_id") else None
            why = None
            if person is not None and (person.status or "active") != "active":
                why = f"{person.full_name} is no longer active"
            elif plan is not None and plan.lifecycle in ("on_hold", "cancelled"):
                work = db.get(ProjectNode, plan.re_node_id)
                why = f"{work.name if work else 'The realization'} is {plan.lifecycle.replace('_', ' ')}"
            if why:
                lose(db, option, i, why, None)
                db.commit()
                n += 1
                break       # the option may have changed: the rest at the next sweep
    return n
