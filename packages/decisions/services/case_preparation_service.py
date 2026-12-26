"""Preparing a qualified case: causal tree, triage, options, brief (DOM-DL §4.1 — the engine prepares, the CDO decides).

Each step is skipped when a person already did it, and a step that fails does not stop the others: what could not be
prepared is returned, and can be done by hand on the case page.
"""
from __future__ import annotations

import json
import logging

from sqlalchemy.orm import Session

from core.ai_json import safe_json_field
from core.models import DecisionBrief, DecisionCase, DecisionOption
from core.timeutil import utcnow

logger = logging.getLogger("strada.decisions.preparation")


def prepare_case(db: Session, case: DecisionCase, user_id: int) -> list:
    """Returns the names of the steps that could not be done. The caller commits."""
    from packages.decisions.services.auto_triage_service import refresh_triage
    failed = []
    for name, step in (("causal_tree", _tree), ("options", _options), ("triage", refresh_triage),
                       ("brief", write_brief)):
        try:
            with db.begin_nested():
                step(db, case, user_id)
        except Exception as exc:
            logger.warning("Case #%s: %s not prepared: %s", case.id, name, exc)
            failed.append(name)
    return failed


def _tree(db: Session, case: DecisionCase, user_id: int) -> None:
    from packages.decisions.services.causal_tree_builder_service import build_causal_tree
    from packages.decisions.services.propagation_service import current_tree
    tree = current_tree(db, case)
    if tree is None or not tree.nodes:
        build_causal_tree(db, case.id, user_id, force=tree is not None)
        db.expire(case, ["causal_trees"])


def _options(db: Session, case: DecisionCase, user_id: int) -> None:
    from packages.decisions.services.option_generator_service import generate_options
    if db.query(DecisionOption.id).filter(DecisionOption.case_id == case.id,
                                          DecisionOption.status.notin_(["rejected", "draft"])).first() is None:
        generate_options(db, case.id, user_id)


def brief_sections(db: Session, case: DecisionCase) -> dict:
    """What the signer reads (DOM-DL §4.7): context, causes, capabilities, constraints, options, and, when no option
    is sufficient, the gap, what holds it back, what inaction costs and the ways out."""
    from packages.decisions.services import evaluation_service as ev
    from packages.decisions.services.propagation_service import current_tree
    tree = current_tree(db, case)
    nodes = list(tree.nodes) if tree else []
    roots = [n for n in nodes if n.is_root_cause]
    cause = (tree.root_cause_summary if tree else "") or (roots[0].label if roots else "")
    cascade = (tree.cascade_summary if tree else "") or ""
    options = db.query(DecisionOption).filter(DecisionOption.case_id == case.id, DecisionOption.status.notin_(
        ["rejected", "no_option", "draft"])).order_by(DecisionOption.pareto_rank.asc().nullslast(),
                                                      DecisionOption.id).all()
    sections = {
        "context": case.description or case.impact_scope or "",
        "causal_tree_summary": cause + (" — " + cascade if cascade else ""),
        "impacted_capabilities": [{"dc_anchor_id": n.ref_dc_anchor_id, "label": n.label} for n in nodes
                                  if n.node_type == "capability_impact"],
        "constraints": [n.label for n in nodes if n.node_type in ("constraint", "resource_change")],
        "candidate_options": [_option_line(o, ev) for o in options],
        "authority_level": case.impact_triage.authority_level if case.impact_triage else "",
        "recommendation_status": "pending",
    }
    if case.no_option_detected:
        sections["no_option"] = _no_option(db, case, options, sections["constraints"])
    return sections


def _option_line(o, ev) -> dict:
    bits = [o.variant, f"{ev.effort_of(o):g} person-days" if ev.effort_of(o) is not None else None]
    for name, score in (("U", o.usability), ("F", o.feasibility)):
        if score is not None and score.total_score is not None:
            bits.append(f"{name} {score.total_score:.2f}")
    missing = len(ev.unassessed(o))
    if missing:
        bits.append(f"{missing} criteria not assessed")
    return {"label": f"{o.title} ({', '.join(b for b in bits if b)})" + (" — proposed" if o.status == "selected" else ""),
            "id": o.id, "title": o.title, "variant": o.variant, "status": o.status, "rank": o.pareto_rank,
            "effort_days": ev.effort_of(o), "cost": ev.cost_of(o),
            "usability": o.usability.total_score if o.usability else None,
            "feasibility": o.feasibility.total_score if o.feasibility else None,
            "reversibility": o.reversibility_score, "contingency": o.contingency_score,
            "delta_of_perfection": o.delta_of_perfection,
            "actions": [f"{a.lever_name}: {a.action_label}" for a in o.lever_actions],
            "not_assessed": ev.unassessed(o)}


def _no_option(db: Session, case: DecisionCase, options: list, constraints: list) -> dict:
    """The gap of the closest option to each threshold, and what is under the sufficiency level."""
    from packages.decisions.services.euf_service import _load_thresholds
    from packages.decisions.services.propagation_service import reach
    thr = _load_thresholds(db, "default")
    floors = {"usability": thr["usability_threshold"], "feasibility": thr["feasibility_threshold"]}
    gap, weak = [], {}
    for o in options:
        for dim, floor in floors.items():
            score = getattr(o, dim)
            total = score.total_score if score else None
            if total is not None and total < floor:
                gap.append({"option": o.title, "dimension": dim, "value": round(total, 2), "needed": floor})
        for c, e in json.loads(o.evaluation or "{}").items():
            if isinstance(e, dict) and e.get("value") is not None and c != "ai" and e["value"] < 0.45:
                weak.setdefault(c, e.get("evidence") or "")
    gap.sort(key=lambda g: g["needed"] - g["value"])
    down = [d["dc"] for d in reach(db, case)["dependents"]]
    return {
        "gap": gap[:3], "holding_back": [{"criterion": c, "why": w} for c, w in weak.items()] or constraints,
        "inaction": {"severity": case.severity, "exposed_capabilities": down},
        "ways_out": ["acquire_resource", "relax_constraint", "accept_no_option"],
    }


def write_brief(db: Session, case: DecisionCase, user_id: int) -> DecisionBrief:
    """Create or refresh the brief of a case; what people wrote in it is kept. A frozen brief is not touched."""
    brief = case.brief
    if brief is not None and brief.status == "frozen":
        return brief
    sections = brief_sections(db, case)
    if brief is None:
        brief = DecisionBrief(case_id=case.id, tenant_id=getattr(case, "tenant_id", None) or "default",
                              created_by=user_id, created_at=utcnow(), source_artefacts="[]")
        db.add(brief)
    else:
        note = safe_json_field(brief.sections, default={}, expect_type=dict).get("no_option_exit_note")
        if note:
            sections["no_option_exit_note"] = note
    brief.title = f"Decision Brief — {case.title}"[:300]
    brief.sections = json.dumps(sections, ensure_ascii=False)
    signed = [a for a in safe_json_field(brief.source_artefacts, default=[], expect_type=list)
              if isinstance(a, dict) and a.get("type") == "signed_brief"]     # what earlier signatures approved
    brief.source_artefacts = json.dumps(signed + [
        {"type": t, "id": i, "label": f"{lab} #{i}"} for t, i, lab in (
            ("signal", case.signal_id, "Signal"), ("tension", case.tension_id, "Tension"),
            ("collection_run", case.collection_run_id, "Collection run")) if i], ensure_ascii=False)
    brief.status = "draft"
    brief.updated_by, brief.updated_at = user_id, utcnow()
    db.flush()
    db.expire(case, ["brief"])
    return brief


def refresh_brief(db: Session, case: DecisionCase) -> None:
    """Bring the figures of an open brief up to date (options, level, gap), without touching what people wrote: a
    list of options someone rewrote is text, not figures. The signer must not read yesterday's evaluation."""
    brief = case.brief
    if brief is None or brief.status == "frozen":
        return
    kept, fresh = safe_json_field(brief.sections, default={}, expect_type=dict), brief_sections(db, case)
    shown = kept.get("candidate_options")
    if not shown or all(isinstance(x, dict) for x in shown):
        kept["candidate_options"] = fresh["candidate_options"]
    kept["authority_level"] = fresh["authority_level"]
    kept.pop("no_option", None)
    if "no_option" in fresh:
        kept["no_option"] = fresh["no_option"]
    brief.sections, brief.updated_at = json.dumps(kept, ensure_ascii=False), utcnow()
    db.flush()
