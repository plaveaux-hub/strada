"""What each E/U/F criterion of an option is worth, and why (DOM-DL §5).

A criterion is *assessed* (a person said so), *derived* (computed from what STRADA knows, with the evidence written
next to it) or *not assessed*. There is no default figure: a criterion nobody assessed and nothing supports has no
value, stays out of the score, is listed on the screen, and blocks the signature.
"""
from __future__ import annotations

import json
from typing import Optional

from sqlalchemy.orm import Session

from core.ai_json import safe_json_field
from core.timeutil import utcnow

ELIGIBILITY = ("compliance_ok", "risk_tolerance_ok", "policy_compatibility_ok", "strategic_criticality_ok")
USABILITY = ("reusability", "governability", "cost_value_ratio", "feature_unlock_potential")
FEASIBILITY = ("dependencies_bound", "data_prerequisites_met", "skill_prerequisites_met", "budget_available",
               "effort_absorbable")
CRITERIA = ELIGIBILITY + USABILITY + FEASIBILITY
SCALE = (0.0, 0.25, 0.5, 0.75, 1.0)              # what a person can choose: not at all … fully
SYSTEMIC = 6                                      # capabilities reached by a systemic decision (§4.4)
_IMPORTANCE = {"critical": 1.0, "highly_significant": 0.8, "significant": 0.6, "some_value": 0.3, "no_value": 0.0}
_BUDGET = {"funded": 1.0, "partial": 0.5, "unfunded": 0.2}      # unfunded: only by reallocation, not impossible


def _loads(raw, default):
    return safe_json_field(raw, default=default, expect_type=type(default)) if raw else default


def _val(value, evidence: str) -> dict:
    return {"value": round(max(0.0, min(1.0, float(value))), 3), "basis": "derived", "evidence": evidence}


def effort_of(option) -> Optional[float]:
    """Person-days of the option; None when an action has no effort."""
    days = [a.effort_days if a.effort_days is not None else getattr(getattr(a, "template", None), "effort_days", None)
            for a in option.lever_actions or []]
    return float(sum(days)) if days and None not in days else None


def cost_of(option) -> Optional[float]:
    """Direct cost of the option; None when no action has one."""
    costs = [a.cost if a.cost is not None else getattr(a.template, "cost_estimate", None)
             for a in option.lever_actions or []]
    known = [c for c in costs if c is not None]
    return float(sum(known)) if known else None


def _levels(db: Session, project_id: int, dcs, sub: Optional[str] = None) -> dict:
    """{dc: mean commitment status 0–1} for the DCs that have one (all dimensions, or one)."""
    from core.models import DC_STATUS_SCORE, DCStateIndicator
    q = db.query(DCStateIndicator).filter(DCStateIndicator.project_id == project_id,
                                          DCStateIndicator.dc_anchor_id.in_(list(dcs) or [""]),
                                          DCStateIndicator.dimension == "ppsd")
    if sub:
        q = q.filter(DCStateIndicator.ppsd_sub == sub)
    out: dict = {}
    for ind in q:
        if ind.current_value in DC_STATUS_SCORE:
            out.setdefault(ind.dc_anchor_id, []).append(DC_STATUS_SCORE[ind.current_value])
    return {dc: sum(v) / len(v) for dc, v in out.items()}


# ── Usability ────────────────────────────────────────────────────────────────

def _reusability(db, option, ctx) -> Optional[dict]:
    if not ctx["dcs"]:
        return None
    n, f = ctx["reach"]["count"], len(_loads(option.features, []))
    return _val((n + f) / SYSTEMIC, f"{n} capability(ies) and {f} feature(s) benefit; {SYSTEMIC} or more = full score")


def _governability(db, option, ctx) -> Optional[dict]:
    from core.models import CitizenshipRaci, DCAccountability, DOMActivation, Stakeholder
    dcs, pid = ctx["dcs"], ctx["project_id"]
    if not dcs:
        return None
    held = {a.dc_anchor_id for a in db.query(DCAccountability).filter(
        DCAccountability.project_id == pid, DCAccountability.dc_anchor_id.in_(dcs),
        DCAccountability.role == "accountable", DCAccountability.valid_to.is_(None))}
    held |= {r for (r,) in db.query(CitizenshipRaci.dc_node_id).join(
        Stakeholder, Stakeholder.id == CitizenshipRaci.stakeholder_id).filter(
        Stakeholder.project_id == pid, CitizenshipRaci.raci_value == "A", CitizenshipRaci.dc_node_id.in_(dcs))}
    held |= {d for (d,) in db.query(DOMActivation.dom_node_id).filter(
        DOMActivation.project_id == pid, DOMActivation.assigned_to.isnot(None), DOMActivation.dom_node_id.in_(dcs))}
    if not held:
        return None          # nobody recorded who answers for them: that is unknown, not "ungoverned"
    return _val(len(held) / len(dcs), f"{len(held)} of {len(dcs)} affected capability(ies) have someone accountable")


def _cost_value(db, option, ctx) -> Optional[dict]:
    from core.models import DecisionOption, ProjectEdge
    effort = effort_of(option)
    if effort is None or not ctx["dcs"]:
        return None
    impacts = [_IMPORTANCE[i] for (i,) in db.query(ProjectEdge.impact).filter(
        ProjectEdge.project_id == ctx["project_id"], ProjectEdge.target_type == "dom_node",
        ProjectEdge.target_id.in_(ctx["dcs"])) if i in _IMPORTANCE]
    if not impacts:
        return None
    others = [e for e in (effort_of(o) for o in db.query(DecisionOption).filter(
        DecisionOption.case_id == option.case_id, DecisionOption.status.notin_(["rejected", "no_option"]))) if e]
    share = effort / max([effort, *others])
    value = max(impacts)
    return _val(value / (value + share) if value else 0.0,
                f"value {value:.1f} (highest importance in the matrices) against {effort:g} person-days, "
                f"{share:.0%} of the heaviest option")


def _features(db, option, ctx) -> Optional[dict]:
    if option.features is None:
        return None
    names = _loads(option.features, [])
    return _val(min(1.0, len(names) / 3), "Unlocks: " + ", ".join(names[:4]) + "; 3 or more = full score"
                if names else "No feature unlocked")


# ── Feasibility ──────────────────────────────────────────────────────────────

def _dependencies(db, option, ctx) -> Optional[dict]:
    from packages.decisions.services import propagation_service as prop
    if not ctx["dcs"]:
        return None
    needed = prop.providers(db, ctx["project_id"], ctx["dcs"])
    if not needed:
        return _val(1.0, "The affected capabilities rely on no other one (relations of weight 4 and more)")
    levels = _levels(db, ctx["project_id"], needed)
    if not levels:
        return None
    ok = sorted(d for d, v in levels.items() if v >= 0.5)
    return _val(len(ok) / len(levels), f"{len(ok)} of {len(levels)} capabilities they rely on hold their level"
                + (f" ({len(needed) - len(levels)} without a level)" if len(needed) > len(levels) else ""))


def _precondition(db, option, ctx, kind: str, sub: str) -> Optional[dict]:
    items = _loads(option.preconditions, {}).get(kind) or []
    answered = [i for i in items if i.get("ready") is not None]
    if answered and len(answered) == len(items):
        ready = [i["label"] for i in answered if i["ready"]]
        missing = [i["label"] for i in answered if not i["ready"]]
        return {**_val(len(ready) / len(items), f"{len(ready)} of {len(items)} ready"
                       + (f"; missing: {', '.join(missing[:3])}" if missing else "")), "basis": "assessed"}
    levels = _levels(db, ctx["project_id"], ctx["dcs"], sub)
    if not levels:
        return None
    return _val(sum(levels.values()) / len(levels),
                f"commitment status of the affected capabilities on the {sub} dimension")


def _budget(db, option, ctx) -> Optional[dict]:
    from core.models import DCStateIndicator
    cost, envelope = cost_of(option), ctx["means"]["budget"]
    if cost is not None and envelope is not None:
        return _val(1.0 if cost <= 0 else envelope / cost, f"cost {cost:,.0f} against {envelope:,.0f} available")
    states = [s for (s,) in db.query(DCStateIndicator.current_value).filter(
        DCStateIndicator.project_id == ctx["project_id"], DCStateIndicator.dc_anchor_id.in_(ctx["dcs"] or [""]),
        DCStateIndicator.dimension == "budget") if s in _BUDGET]
    if not states:
        return None
    worst = min(states, key=_BUDGET.get)
    return _val(_BUDGET[worst], f"budget state of the affected capabilities: {worst}")


def _effort(db, option, ctx) -> Optional[dict]:
    effort, capacity = effort_of(option), ctx["means"]["capacity_days"]
    if effort is None or capacity is None:
        return None
    m = ctx["ai"]["multiplier"]
    return _val(1.0 if effort <= 0 else capacity * m / effort,
                f"{effort:g} person-days needed, {capacity:g} available"
                + (f", ×{m:.2f} with authorised AI" if m > 1 else ""))


_DERIVE = {
    "reusability": _reusability, "governability": _governability, "cost_value_ratio": _cost_value,
    "feature_unlock_potential": _features, "dependencies_bound": _dependencies,
    "data_prerequisites_met": lambda d, o, c: _precondition(d, o, c, "data", "data"),
    "skill_prerequisites_met": lambda d, o, c: _precondition(d, o, c, "skills", "people"),
    "budget_available": _budget, "effort_absorbable": _effort,
}


# ── AI-deployability (§5.4): what AI speeds up in the execution, inside the policy ──

def ai_effect(db: Session, option, project_id: int) -> dict:
    """{ability, able, authorised, multiplier, conditions}. The multiplier applies to Effort only.

    able: share of the effort AI can accelerate or unblock (augmentation improves quality, not speed);
    authorised: the part of it the active policy profile allows today; a pending approval counts for nothing yet."""
    from packages.decisions.services.ai_policy_service import get_active_profile
    out = {"ability": "none", "able": 0.0, "authorised": 0.0, "multiplier": 1.0, "conditions": []}
    total = effort_of(option)
    actions = [(a.lever_name, a.ai_ability or getattr(a.template, "ai_ability", None) or "none",
                a.effort_days if a.effort_days is not None else getattr(a.template, "effort_days", None) or 0)
               for a in option.lever_actions or []]
    for level in ("unblocking", "acceleration", "augmentation"):
        if any(ability == level for _, ability, _ in actions):
            out["ability"] = level
            break
    if not total:
        return out
    fast = [(lever, days) for lever, ability, days in actions if ability in ("acceleration", "unblocking")]
    out["able"] = round(sum(d for _, d in fast) / total, 3)
    if not fast:
        return out
    profile = get_active_profile(db, project_id)
    if profile is None:
        out["conditions"].append("No AI policy profile: AI counts for nothing in the feasibility")
        return out
    if out["able"] < (profile.deployability_threshold or 0):
        out["conditions"].append(f"AI can act on {out['able']:.0%} of the effort only, under the policy threshold "
                                 f"of {profile.deployability_threshold:.0%}")
        return out
    scope, allowed = _loads(profile.component_deployability, {}), 0.0
    for lever, days in fast:
        rule = scope.get(lever.lower(), 1.0)
        if isinstance(rule, dict):
            wait = rule.get("pending_days")
            out["conditions"].append(f"AI on the {lever} lever awaits an approval"
                                     + (f", expected in {wait} days" if wait else ""))
            rule = 0.0
        elif not rule:
            out["conditions"].append(f"AI is excluded on the {lever} lever")
        allowed += days * float(rule or 0)
    out["conditions"] = list(dict.fromkeys(out["conditions"]))
    out["authorised"] = round(allowed / total, 3)
    gain = max(1.0, min(1.5, float(profile.global_multiplier or 1.0))) - 1.0
    out["multiplier"] = round(1.0 + out["authorised"] * gain, 3)
    return out


# ── Eligibility (§5.1) ───────────────────────────────────────────────────────

def _eligibility(db: Session, option, ctx) -> dict:
    from packages.decisions.services.eligibility_rule_engine import evaluate_option
    out = {}
    rules = evaluate_option(db, option.id, ctx["project_id"])
    for c in ELIGIBILITY:
        hit = [n for n in rules.notes if n.startswith(f"[{c}]")]
        if not rules.flags.get(c, True):
            soft = c in rules.conditioned
            out[c] = {"value": 0.5 if soft else 0.0, "basis": "derived",
                      "evidence": "; ".join(h.split("] ", 1)[1] for h in hit) or "project rule"}
    if "strategic_criticality_ok" not in out and ctx["dcs"]:
        from core.models import ProjectEdge
        impacts = {i for (i,) in db.query(ProjectEdge.impact).filter(
            ProjectEdge.project_id == ctx["project_id"], ProjectEdge.target_type == "dom_node",
            ProjectEdge.target_id.in_(ctx["dcs"]))}
        if impacts & {"critical", "highly_significant"}:
            out["strategic_criticality_ok"] = _val(1, "critical or highly significant in the matrices")
        elif impacts:
            out["strategic_criticality_ok"] = _val(0.5, "not critical in the matrices: may be deferred")
    out.setdefault("policy_compatibility_ok", _val(1, "no project rule against it"))
    return out


# ── The whole evaluation ─────────────────────────────────────────────────────

def context(db: Session, option) -> dict:
    from packages.decisions.services import propagation_service as prop
    from packages.decisions.services.action_library_service import means
    case = option.case
    reached = prop.reach(db, case)
    return {"project_id": case.project_id, "dcs": reached["affected"], "reach": reached,
            "means": means(db, case.project_id), "ai": ai_effect(db, option, case.project_id)}


def evaluate(db: Session, option) -> dict:
    """{criterion: {value, basis, evidence}} for every criterion, plus "ai". Stored on the option."""
    if option.case is None:
        return {}
    ctx = context(db, option)
    out = _eligibility(db, option, ctx)
    for name, derive in _DERIVE.items():
        found = derive(db, option, ctx)
        if found:
            out[name] = found
    for name, said in _loads(option.assessments, {}).items():       # a person's judgement comes first
        if name in CRITERIA and said.get("value") is not None:
            out[name] = {"value": float(said["value"]), "basis": "assessed", "by": said.get("by"),
                         "evidence": said.get("note") or ""}
    for name in CRITERIA:
        out.setdefault(name, {"value": None, "basis": "not_assessed", "evidence": ""})
    from packages.decisions.services.contingency_service import apply_losses
    apply_losses(option, out)
    out["ai"] = ctx["ai"]
    option.evaluation = json.dumps(out, ensure_ascii=False)
    return out


def of(option) -> dict:
    """The last evaluation of an option."""
    return _loads(option.evaluation, {})


def assessments(option) -> dict:
    """What people said of an option: {criterion: {value, note, by, at}}."""
    return _loads(option.assessments, {})


def unassessed(option) -> list:
    """Criteria without any value; all of them when the option was never evaluated."""
    ev = of(option)
    return [c for c in CRITERIA if (ev.get(c) or {}).get("value") is None]


def eligibility_inputs(ev: dict) -> dict:
    """The evaluation in the form compute_eligibility reads. An unassessed flag does not eliminate."""
    values = {c: (ev.get(c) or {}).get("value") for c in ELIGIBILITY}
    flags = {c: v is None or v >= 1 for c, v in values.items()}
    notes = {c: ev[c]["evidence"] for c in ELIGIBILITY if values[c] is not None and values[c] < 1}
    refused = [c for c, v in values.items() if v is not None and v <= 0]
    conditions = [] if refused else [f"{c.replace('_ok', '').replace('_', ' ')}: {n or 'condition to be met'}"
                                     for c, n in notes.items()]
    return {**flags, "conditions": conditions, "notes": notes}


def assess(db: Session, option, criterion: str, value, note: str, user) -> None:
    """Record a person's judgement on a criterion; an empty value removes it. The caller re-runs the evaluation."""
    if criterion not in CRITERIA:
        raise ValueError(f"Unknown criterion '{criterion}'")
    said = _loads(option.assessments, {})
    if value in (None, ""):
        said.pop(criterion, None)
    else:
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise ValueError("The value must be a number between 0 and 1")
        if not 0 <= number <= 1:
            raise ValueError("The value must be a number between 0 and 1")
        if criterion in ELIGIBILITY and number < 1 and not (note or "").strip():
            raise ValueError("Say why the option is conditioned or refused")
        said[criterion] = {"value": number, "note": (note or "").strip()[:500], "at": utcnow().isoformat(),
                           "by": getattr(user, "display_name", None) or getattr(user, "username", None)}
    option.assessments = json.dumps(said, ensure_ascii=False)
    option.updated_at = utcnow()


def rerun_case(db: Session, case_id: int, user_id: int):
    """Evaluate every live option of the case again and rank them. The caller commits."""
    from core.models import DecisionOption
    from packages.decisions.services.euf_service import run_euf_pipeline
    from packages.decisions.services.pareto_service import compute_pareto_front
    for (oid,) in db.query(DecisionOption.id).filter(DecisionOption.case_id == case_id, DecisionOption.status.notin_(
            ["rejected", "no_option"])).order_by(DecisionOption.id).all():
        run_euf_pipeline(db, oid, user_id)
    db.flush()
    from packages.decisions.services.contingency_service import score
    for option in db.query(DecisionOption).filter(DecisionOption.case_id == case_id,
                                                  DecisionOption.status.in_(["feasible", "selected"])):
        score(db, option)
    return compute_pareto_front(db, case_id, user_id)
