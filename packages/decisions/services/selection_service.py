"""Choosing an option, and what must be true before it is signed (DOM-DL §4.4, §5.5, principles 1, 3 and 5).

Choosing is the analyst's proposal: the case stays at options_ready and the other options stay open. Only
validation_service.validate_case, at the authority level of the triage, makes the decision.
"""
from __future__ import annotations

import json
from typing import Optional

from sqlalchemy.orm import Session

from core.ai_json import safe_json_field
from core.models import DecisionCase, DecisionOption
from core.timeutil import utcnow

IRREVERSIBLE = 0.30         # reversibility score under which an option needs a written justification
LIVE = ("generated", "eligible", "usable", "feasible", "selected")
CHOOSABLE = ("feasible", "selected")
NO_SUFFICIENT_REASON = "No option is sufficient: level 3 until the CDO decides otherwise (DOM-DL §4.4)"


def selected_option(db: Session, case_id: int) -> Optional[DecisionOption]:
    return db.query(DecisionOption).filter(DecisionOption.case_id == case_id,
                                           DecisionOption.status == "selected").first()


def is_irreversible(option) -> bool:
    return option.reversibility_score is not None and option.reversibility_score < IRREVERSIBLE


def is_sufficient(db: Session, option) -> bool:
    """Viable and above the three sufficiency thresholds."""
    from packages.decisions.services.pareto_service import option_is_sufficient
    return option.status in CHOOSABLE and option_is_sufficient(db, option)


def refresh_no_option(db: Session, case: DecisionCase) -> bool:
    """Set case.no_option_detected from its options. While a live option still has criteria nobody assessed, the
    question is open: "not assessed" is not "insufficient"."""
    from packages.decisions.services.evaluation_service import unassessed
    options = db.query(DecisionOption).filter(DecisionOption.case_id == case.id,
                                              DecisionOption.status.notin_(["rejected", "draft"])).all()
    if any(o.status == "no_option" for o in options) and not any(o.status in LIVE for o in options):
        none = True
    elif any(is_sufficient(db, o) for o in options):
        none = False
    else:
        none = bool(options) and not any(o.status in LIVE and unassessed(o) for o in options)
    case.no_option_detected = none
    return none


def select_option(db: Session, case: DecisionCase, option: DecisionOption, user_id: int) -> None:
    """Propose an option. Raises ValueError with a message for the screen. The caller commits."""
    from packages.decisions.services.auto_triage_service import refresh_triage
    from packages.decisions.services.case_preparation_service import refresh_brief
    from packages.decisions.services.consequence_service import auto_project_from_case
    if case.status != "options_ready":
        raise ValueError(f"The case is '{case.status}': an option is chosen while the options are being compared")
    if option.status not in CHOOSABLE:
        raise ValueError(f"Cannot select an option with status '{option.status}'")
    for other in db.query(DecisionOption).filter(DecisionOption.case_id == case.id, DecisionOption.id != option.id,
                                                 DecisionOption.status == "selected"):
        other.status, other.updated_at = "feasible", utcnow()
    option.status = "selected"
    option.updated_at = case.updated_at = utcnow()
    db.flush()
    refresh_triage(db, case, user_id)                       # an irreversible option raises the level
    auto_project_from_case(db, case.id, user_id)            # the theory of change to be reviewed, then signed
    refresh_brief(db, case)
    from packages.decisions.services.case_journey_service import hand_over
    hand_over(db, case, user_id)                            # ready to sign: the signer is told


def close_the_others(db: Session, case: DecisionCase, option: Optional[DecisionOption]) -> None:
    """At the signature, and not before: the options that were not chosen are set aside."""
    q = db.query(DecisionOption).filter(DecisionOption.case_id == case.id,
                                        DecisionOption.status.notin_(["rejected", "no_option"]))
    for other in q.all():
        if option is None or other.id != option.id:
            other.status, other.updated_at = "rejected", utcnow()
            other.rejection_reason = (f"Not selected — option #{option.id} was approved." if option
                                      else "No option was approved.")


def signature_blockers(db: Session, case: DecisionCase, option: Optional[DecisionOption] = None) -> list:
    """What is missing before the case can be approved: [{code, detail}]. Empty = it can be signed."""
    from core.models import ConsequenceProjection
    from packages.decisions.services import evaluation_service as ev
    option = option or selected_option(db, case.id)
    if option is None:
        return [{"code": "no_selection", "detail": []}]
    out = []
    level = case.impact_triage.authority_level if case.impact_triage else None
    if level is None:
        out.append({"code": "no_triage", "detail": []})
    if option.status != "selected":
        out.append({"code": "not_viable", "detail": [option.status]})
    # Level 1 is a local, reversible correction: the four eligibility questions are enough. Above, all of them.
    asked = ev.ELIGIBILITY if level == "level_1" else ev.CRITERIA
    missing = [c for c in ev.unassessed(option) if c in asked]
    if missing:
        out.append({"code": "not_assessed", "detail": missing})
    if is_irreversible(option) and not (option.reversibility_justification or "").strip():
        out.append({"code": "irreversible", "detail": []})
    if db.query(ConsequenceProjection.id).filter(ConsequenceProjection.case_id == case.id).first() is None:
        out.append({"code": "no_projection", "detail": []})
    return out


BLOCKER_TEXT = {
    "no_selection": "No option is selected. Select an option before approving.",
    "no_triage": "The authority level has not been computed.",
    "not_viable": "The selected option is no longer viable.",
    "not_assessed": "Criteria nobody assessed: {detail}.",
    "irreversible": "The option is hard to reverse: write the justification first.",
    "no_projection": "The expected consequences are not written.",
}


def blocker_messages(blockers: list) -> list:
    return [BLOCKER_TEXT[b["code"]].format(detail=", ".join(d.replace("_", " ") for d in b["detail"]))
            for b in blockers]


# ── An option written by hand (DOM-DL §4.3: the CDO composes, the engine proposes) ──

def _actions_of(db: Session, case: DecisionCase, data: dict) -> list:
    """The actions of an option written by hand: copies of library actions, and free ones."""
    from core.models import LeverActionTemplate, OptionLeverAction
    from core.models.decisions import ACTION_LEVERS
    ids = [int(i) for i in data.get("template_ids") or [] if str(i).isdigit()]
    templates = db.query(LeverActionTemplate).filter(LeverActionTemplate.project_id == case.project_id,
                                                     LeverActionTemplate.id.in_(ids or [0])).all()
    free = [a for a in data.get("actions") or [] if isinstance(a, dict) and str(a.get("label") or "").strip()]
    for a in free:
        if str(a.get("lever") or "").title() not in ACTION_LEVERS:
            raise ValueError(f"Unknown lever '{a.get('lever')}'")
    if not templates and not free:
        raise ValueError("An option needs at least one action")
    return [action_from_template(t) for t in templates] + [OptionLeverAction(
        lever_name=str(a["lever"]).title(), action_label=str(a["label"]).strip()[:200], created_at=utcnow(),
        effort_days=_positive(a.get("effort_days")), cost=_positive(a.get("cost")),
        reversible=bool(a.get("reversible", True)), ai_ability="none") for a in free]


def write_option(db: Session, case: DecisionCase, data: dict, user_id: int, option=None) -> DecisionOption:
    """Create or change an option from library actions and free ones. The caller re-runs the evaluation and commits.

    data: title, description, variant, template_ids [int], actions [{lever, label, effort_days, cost, reversible}],
    features [str], hypotheses [str], preconditions {data|skills: [{label, ready}]}
    """
    from core.models.decisions import OPTION_VARIANTS
    if case.status not in ("qualified", "options_ready"):
        raise ValueError(f"The case is '{case.status}': its options can no longer be changed")
    title = str(data.get("title") or "").strip()
    if not title:
        raise ValueError("Give the option a name")
    actions = _actions_of(db, case, data)
    if option is None:
        option = DecisionOption(case_id=case.id, status="generated", auto_generated=False, created_by=user_id,
                                created_at=utcnow(), tenant_id=getattr(case, "tenant_id", None) or "default")
        db.add(option)
    option.title = title[:300]
    option.description = str(data.get("description") or "").strip() or None
    option.variant = data.get("variant") if data.get("variant") in OPTION_VARIANTS else "medium"
    option.updated_at = utcnow()
    if option.id:       # a reopened case may have tasks made from the actions being replaced
        from core.models import ExecutionTask
        db.query(ExecutionTask).filter(ExecutionTask.option_id == option.id).update(
            {ExecutionTask.option_lever_action_id: None}, synchronize_session=False)
    option.lever_actions = actions
    if "features" in data:
        option.features = json.dumps([str(f).strip() for f in data["features"] if str(f).strip()], ensure_ascii=False)
    if "hypotheses" in data:
        option.hypotheses = json.dumps([str(h).strip() for h in data["hypotheses"] if str(h).strip()],
                                       ensure_ascii=False)
    if "preconditions" in data:
        option.preconditions = json.dumps(data["preconditions"], ensure_ascii=False)
    db.flush()
    if case.status == "qualified":
        case.status, case.status_changed_at = "options_ready", utcnow()
    return option


def action_from_template(t):
    """An action of an option: a copy, so that a later change of the library does not rewrite a decision."""
    from core.models import OptionLeverAction
    return OptionLeverAction(template_id=t.id, lever_name=t.lever.lever_name, action_label=t.label,
                             effort_days=t.effort_days, cost=t.cost_estimate, reversible=t.reversible,
                             ai_ability=t.ai_ability, created_at=utcnow())


def _positive(raw) -> Optional[float]:
    if raw in (None, ""):
        return None
    try:
        return max(0.0, float(str(raw).replace(",", ".")))
    except ValueError:
        raise ValueError("Effort and cost must be numbers")


def loads(raw, default):
    return safe_json_field(raw, default=default, expect_type=type(default)) if raw else default
