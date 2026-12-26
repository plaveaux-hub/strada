"""
re_effect_service — what a Realization does to capabilities, the dependency-aware slippage check
and the capability roadmap.

Rules (decided with Pascal on 6 November 2026):
  * An effect sits on an L1, L2 or L3 node and one PPSD dimension. An L1/L2 effect covers the
    capabilities below it and NEVER writes the indicators of a child DC.
  * Effects are refined progressively: a refinement is a new revision, the previous one is kept.
    Approval of the RE freezes the baseline; later revisions inherit it.
  * Dependency-aware tolerance: when RE B relies (required) on a DC that RE A creates or raises, B
    can only start once A delivers. A's effective tolerance is the smaller of its own tolerance and
    the room between A's forecast end and B's planned start. If A's delivery passes B's start, B is
    flagged at risk by dependency and its stakeholders are notified. Arithmetic only, no AI.
  * The human value has the final word: the capability roadmap shows the analyst's DC state
    indicator first and the derived value beside it, with the provenance of each.
"""
from __future__ import annotations
from core.timeutil import utcnow

import logging
from datetime import date
from typing import Optional

from sqlalchemy.orm import Session

from core.models import (
    DCRELink, DOMNode, ProjectNode, REEffect, REPlan,
    RE_EFFECT_DIMENSIONS, RE_EFFECT_LEVELS, RE_PLAN_SOURCES,
)
from . import re_plan_service as plans

logger = logging.getLogger("strada.re_effects")

TAXONOMY_LEVELS = ("macro_process", "l2_capability", "l3_sub_capability")
CHANGING_ACTIONS = ("creation", "rescoping", "evolution")


# ── taxonomy helpers ─────────────────────────────────────────────────────────
# The DOM taxonomy is immutable at runtime. Its parent/children maps are read once per database
# session (Session.info) instead of once per call: the ExCom page made ~600 queries, half of them
# one SELECT per ancestor step (ISO 25010 audit, 28 Nov 2026). The cache is dropped whenever the
# session itself writes a DOMNode, so a test or an upgrade script that edits the taxonomy sees it.

_TAXO_KEY = "_dom_taxonomy_maps"


def _taxonomy(db: Session) -> tuple:
    maps = db.info.get(_TAXO_KEY)
    if maps is None:
        parent: dict = {}
        children: dict = {}
        for nid, par in db.query(DOMNode.id, DOMNode.parent_id):
            parent[nid] = par
            if par is not None:
                children.setdefault(par, []).append(nid)
        maps = db.info[_TAXO_KEY] = (parent, children)
    return maps


def _drop_taxonomy_cache(session, flush_context, instances) -> None:
    if any(isinstance(o, DOMNode) for o in (*session.new, *session.dirty, *session.deleted)):
        session.info.pop(_TAXO_KEY, None)


from sqlalchemy import event as _event  # noqa: E402
from sqlalchemy.orm import Session as _SessionCls  # noqa: E402

if not _event.contains(_SessionCls, "before_flush", _drop_taxonomy_cache):
    _event.listen(_SessionCls, "before_flush", _drop_taxonomy_cache)


def _children_map(db: Session) -> dict:
    return _taxonomy(db)[1]


def descendants(db: Session, dom_node_id: str, children: Optional[dict] = None) -> set:
    children = children if children is not None else _children_map(db)
    seen, stack = set(), list(children.get(dom_node_id, []))
    while stack:
        n = stack.pop()
        if n not in seen:
            seen.add(n)
            stack.extend(children.get(n, []))
    return seen


def ancestors(db: Session, dom_node_id: str) -> set:
    parent = _taxonomy(db)[0]
    out, cur = set(), parent.get(dom_node_id)
    while cur is not None and cur not in out:
        out.add(cur)
        cur = parent.get(cur)
    return out


# ── effects ──────────────────────────────────────────────────────────────────

def _current(db: Session, project_id: int, re_node_id: int):
    return db.query(REEffect).filter(REEffect.project_id == project_id, REEffect.re_node_id == re_node_id,
                                     REEffect.superseded_at.is_(None))


def set_effect(db: Session, *, project_id: int, re_node_id: int, dom_node_id: str, dimension: str,
               to_level: str, from_level: Optional[str] = None, when: Optional[str] = None,
               source: str = "analyst", reason: Optional[str] = None, user_id: Optional[int] = None) -> REEffect:
    """Create the effect, or refine it (new revision, previous one kept)."""
    plan = plans.get_plan(db, project_id=project_id, re_node_id=re_node_id)
    node = db.get(ProjectNode, re_node_id)
    if node is None or node.project_id != project_id or node.level != "realization":
        raise ValueError("Realization not found in this project.")
    if plan is not None and plan.lifecycle in ("cancelled", "effect_verified"):
        raise ValueError(f"A {plan.lifecycle.replace('_', ' ')} realization is closed.")
    dom = db.get(DOMNode, dom_node_id)
    if dom is None or dom.level not in TAXONOMY_LEVELS:
        raise ValueError("The effect must sit on an L1, L2 or L3 capability of the DOM taxonomy.")
    if dimension not in RE_EFFECT_DIMENSIONS:
        raise ValueError(f"Invalid dimension '{dimension}'. Allowed: {RE_EFFECT_DIMENSIONS}")
    if to_level not in RE_EFFECT_LEVELS:
        raise ValueError(f"Invalid level '{to_level}'. Allowed: {RE_EFFECT_LEVELS}")
    if from_level not in (None, *RE_EFFECT_LEVELS):
        raise ValueError(f"Invalid starting level '{from_level}'. Allowed: {RE_EFFECT_LEVELS}")
    if source not in RE_PLAN_SOURCES:
        raise ValueError(f"Invalid source '{source}'. Allowed: {RE_PLAN_SOURCES}")

    effect_date = None
    if when:
        if plan is None or not plan.grain:
            raise ValueError("Plan the realization (grain and dates) before dating an effect.")
        effect_date = plans.parse_period(when, plan.grain, end=True, strategic=plans.get_strategic_period(db))

    previous = (_current(db, project_id, re_node_id)
                .filter(REEffect.dom_node_id == dom_node_id, REEffect.dimension == dimension).first())
    approved = plan is not None and plan.approved_at is not None
    row = REEffect(project_id=project_id, re_node_id=re_node_id, dom_node_id=dom_node_id, dimension=dimension,
                   from_level=from_level, to_level=to_level, effect_label=when or None, effect_date=effect_date,
                   source=source, reason=reason, created_by=user_id, revision=1)
    if previous is not None:
        previous.superseded_at = utcnow()
        row.revision = previous.revision + 1
        row.baseline_level, row.baseline_date = previous.baseline_level, previous.baseline_date
        if from_level is None:
            row.from_level = previous.from_level
    db.add(row)
    db.commit()
    return row


def retire_effect(db: Session, *, effect_id: int, project_id: int, reason: Optional[str] = None,
                  user_id: Optional[int] = None) -> bool:
    """Close an effect without replacement (history kept)."""
    row = db.get(REEffect, effect_id)
    if row is None or row.project_id != project_id or row.superseded_at is not None:
        return False
    row.superseded_at = utcnow()
    row.reason = ((row.reason or "") + (f" | retired: {reason}" if reason else " | retired"))[:300]
    db.commit()
    return True


def freeze_baseline(db: Session, *, project_id: int, re_node_id: int) -> int:
    """At approval: the current effects become the committed baseline."""
    n = 0
    for e in _current(db, project_id, re_node_id):
        e.baseline_level, e.baseline_date = e.to_level, e.effect_date
        n += 1
    return n


def serialize(e: REEffect, *, children: Optional[dict] = None, db: Optional[Session] = None,
              siblings: Optional[list] = None) -> dict:
    out = {
        "id": e.id, "re_node_id": e.re_node_id, "dom_node_id": e.dom_node_id, "dimension": e.dimension,
        "from_level": e.from_level, "to_level": e.to_level, "when": e.effect_label,
        "date": e.effect_date.isoformat() if e.effect_date else None, "revision": e.revision,
        "current": e.superseded_at is None, "source": e.source, "reason": e.reason,
        "baseline": {"level": e.baseline_level, "date": e.baseline_date.isoformat() if e.baseline_date else None},
        "verified": ({"at": e.verified_at.isoformat(), "level": e.verified_level, "note": e.verification_note}
                     if e.verified_at else None),
    }
    if db is not None:
        dom = e.dom_node or db.get(DOMNode, e.dom_node_id)
        out["dom_label"] = dom.label_en if dom else e.dom_node_id
        out["dom_level"] = dom.level if dom else None
        below = descendants(db, e.dom_node_id, children)
        out["covers"] = len(below)
        out["refined_by"] = [s.dom_node_id for s in (siblings or [])
                             if s.dimension == e.dimension and s.dom_node_id in below]
    return out


def list_effects(db: Session, *, project_id: int, re_node_id: int, history: bool = False) -> list:
    q = db.query(REEffect).filter(REEffect.project_id == project_id, REEffect.re_node_id == re_node_id)
    rows = q.order_by(REEffect.dom_node_id, REEffect.dimension, REEffect.revision).all()
    current = [r for r in rows if r.superseded_at is None]
    children = _children_map(db)
    return [serialize(r, children=children, db=db, siblings=current) for r in (rows if history else current)]


# ── delivery date and dependency-aware slippage ──────────────────────────────

def current_effects_by_re(db: Session, project_id: int) -> dict:
    """Current (not superseded) effects of every realization of a project, in one query."""
    out: dict = {}
    for e in db.query(REEffect).filter(REEffect.project_id == project_id, REEffect.superseded_at.is_(None)):
        out.setdefault(e.re_node_id, []).append(e)
    return out


def delivery_date(db: Session, plan: REPlan, dc_node_id: str,
                  effects_by_re: Optional[dict] = None) -> Optional[date]:
    """When RE ``plan`` is expected to deliver its effect on a DC: the latest dated effect on that DC or
    on a node above/below it, else the forecast end of the RE."""
    related = {dc_node_id} | ancestors(db, dc_node_id) | descendants(db, dc_node_id)
    effects = (effects_by_re.get(plan.re_node_id, []) if effects_by_re is not None
               else _current(db, plan.project_id, plan.re_node_id))
    dates = [e.effect_date for e in effects if e.dom_node_id in related and e.effect_date]
    return max(dates) if dates else plan.forecast_end


def dependency_report(db: Session, *, project_id: int) -> list:
    """For every RE that creates/raises a DC another RE requires: effective tolerance and dependents at risk."""
    links = db.query(DCRELink).filter(DCRELink.project_id == project_id, DCRELink.dc_node_id.isnot(None)).all()
    all_plans = {p.re_node_id: p for p in db.query(REPlan).filter(REPlan.project_id == project_id)}
    names = {n.id: n.name for n in db.query(ProjectNode).filter(ProjectNode.project_id == project_id,
                                                                ProjectNode.level == "realization")}
    effects_by_re = current_effects_by_re(db, project_id)
    providers: dict = {}
    for l in links:
        if l.dc_action in CHANGING_ACTIONS:
            providers.setdefault(l.dc_node_id, []).append(l.re_node_id)
    report: dict = {}
    for l in links:
        if l.reliance != "required":
            continue
        b_plan = all_plans.get(l.re_node_id)
        if b_plan is None or b_plan.lifecycle in ("cancelled", "delivered", "effect_verified") or not b_plan.forecast_start:
            continue
        for a_id in providers.get(l.dc_node_id, []):
            a_plan = all_plans.get(a_id)
            if a_id == l.re_node_id or a_plan is None or a_plan.lifecycle in ("cancelled", "delivered", "effect_verified"):
                continue
            a_date = delivery_date(db, a_plan, l.dc_node_id, effects_by_re)
            if a_date is None:
                continue
            entry = report.setdefault(a_id, {"re_node_id": a_id, "re_name": names.get(a_id), "own_tolerance_days":
                                             a_plan.slippage_tolerance_days, "dependents": []})
            room = (b_plan.forecast_start - (a_plan.forecast_end or a_date)).days
            entry["dependents"].append({
                "re_node_id": l.re_node_id, "re_name": names.get(l.re_node_id), "dc_node_id": l.dc_node_id,
                "provider_delivery": a_date.isoformat(), "dependent_start": b_plan.forecast_start.isoformat(),
                "room_days": room, "at_risk": a_date > b_plan.forecast_start,
                "late_by_days": max((a_date - b_plan.forecast_start).days, 0)})
    out = []
    for a_id, e in report.items():
        rooms = [d["room_days"] for d in e["dependents"]]
        cands = [x for x in [e["own_tolerance_days"], min(rooms)] if x is not None]
        e["effective_tolerance_days"] = max(min(cands), 0) if cands else None
        e["limited_by_dependency"] = bool(cands) and (e["own_tolerance_days"] is None
                                                      or min(rooms) < e["own_tolerance_days"])
        e["at_risk_dependents"] = [d for d in e["dependents"] if d["at_risk"]]
        out.append(e)
    return sorted(out, key=lambda x: x["re_name"] or "")


def notify_dependency_risks(db: Session, *, project_id: int) -> int:
    """Tell the stakeholders of each RE put at risk by dependency (once per distinct situation)."""
    from core.models.citizenship.collaboration import ProjectNotification
    from packages.notifications.services import re_stakeholder_service as rss
    sent = 0
    for item in dependency_report(db, project_id=project_id):
        for d in item["at_risk_dependents"]:
            ctx = {"provider": item["re_name"], "provider_delivery": d["provider_delivery"],
                   "dependent_start": d["dependent_start"], "late_by_days": d["late_by_days"]}
            audience, _ext = rss._resolve_re_audience(db, project_id=project_id, re_node_ids=[d["re_node_id"]],
                                                      event_type="dependency_risk", context=ctx)
            for uid, info in list(audience.items()):
                exists = db.query(ProjectNotification.id).filter(
                    ProjectNotification.project_id == project_id, ProjectNotification.recipient_id == uid,
                    ProjectNotification.type == "re_stakeholder_dependency_risk",
                    ProjectNotification.object_id == str(d["re_node_id"]),
                    ProjectNotification.message == info["message"]).first()
                if exists:
                    audience.pop(uid)
            if audience:
                rss._send_notifications(db, project_id=project_id, audience=audience, external_emails=[],
                                        event_type="dependency_risk", entity_type="project_node",
                                        entity_id=str(d["re_node_id"]))
                sent += len(audience)
    if sent:
        db.commit()
    return sent


# ── capability roadmap ───────────────────────────────────────────────────────

_ROADMAP_DERIVED = (("in_delivery", "in_progress"),)


def _derive_roadmap_state(lifecycles: list, any_over_tolerance: bool) -> str:
    active = [l for l in lifecycles if l != "cancelled"]
    if not active:
        return "unknown"
    if any_over_tolerance:
        return "delayed"
    if all(l in ("delivered", "effect_verified") for l in active):
        return "completed"
    if "in_delivery" in active or "delivered" in active:
        return "in_progress"
    if all(l == "on_hold" for l in active):
        return "on_hold"
    return "planned"


def _roadmap_natives(db: Session, project_id: int, dc_ids: list) -> tuple:
    """V75-7b: adds to ``dc_ids`` the anchors whose natives some realization changes; returns (natives by anchor,
    ids of the natives a realization changes, {native id: {component: (today, commitment)}})."""
    from core.models.citizenship import DCStateIndicator
    from packages.dc_dashboard.services.unit_service import natives_by_anchor
    nba = natives_by_anchor(db, project_id)
    changed = {r[0] for r in db.query(DCRELink.native_id).filter(
        DCRELink.project_id == project_id, DCRELink.native_id.isnot(None), DCRELink.dc_action.isnot(None)).distinct()}
    for a, lst in nba.items():
        if a not in dc_ids and any(n.id in changed for n in lst):
            dc_ids.append(a)
    levels: dict = {}
    nat_ids = [n.id for a in dc_ids for n in nba.get(a, [])]
    if nat_ids:
        for i in db.query(DCStateIndicator).filter(DCStateIndicator.project_id == project_id,
                                                   DCStateIndicator.native_id.in_(nat_ids),
                                                   DCStateIndicator.dimension == "ppsd"):
            levels.setdefault(i.native_id, {})[i.ppsd_sub] = (i.current_level, i.commitment_level)
    return nba, changed, levels


def _native_rows(natives: list, changed: set, levels: dict) -> list:
    def lv(n, d, k):
        return levels.get(n.id, {}).get(d, (None, None))[k]
    return [{"id": n.id, "name": n.name, "changed": n.id in changed,
             "ppsd_current": {d: lv(n, d, 0) for d in RE_EFFECT_DIMENSIONS},
             "ppsd_commitment": {d: lv(n, d, 1) for d in RE_EFFECT_DIMENSIONS}} for n in natives]


def capability_roadmap(db: Session, *, project_id: int) -> list:
    """One row per DC that some realization changes: derived window, state, budget, effects timeline, and
    the analyst's own state indicators beside the derived ones (the analyst value prevails)."""
    from core.models.citizenship import DCStateIndicator
    dc_ids = [r[0] for r in db.query(DCRELink.dc_node_id).filter(
        DCRELink.project_id == project_id, DCRELink.dc_node_id.isnot(None), DCRELink.dc_action.isnot(None)).distinct()]
    nba, changed_natives, native_levels = _roadmap_natives(db, project_id, dc_ids)
    if not dc_ids:
        return []
    labels = {n.id: n for n in db.query(DOMNode).filter(DOMNode.id.in_(dc_ids))}
    indicators: dict = {}
    for i in db.query(DCStateIndicator).filter(DCStateIndicator.project_id == project_id,
                                               DCStateIndicator.dc_anchor_id.in_(dc_ids)):
        indicators[(i.dc_anchor_id, i.dimension, i.ppsd_sub)] = i
    names = {n.id: n.name for n in db.query(ProjectNode).filter(ProjectNode.project_id == project_id,
                                                                ProjectNode.level == "realization")}
    out = []
    for dc in sorted(dc_ids, key=lambda x: (labels[x].sort_order or 0, x) if x in labels else (0, x)):
        roll = plans.dc_rollup(db, project_id=project_id, dc_node_id=dc)
        lifecycles, over = [], False
        for e in roll["changing"]:
            if e["plan"]:
                lifecycles.append(e["plan"]["lifecycle"])
                over = over or e["plan"]["slippage"]["status"] == "over_tolerance"
        derived_state = _derive_roadmap_state(lifecycles, over)
        related = {dc} | ancestors(db, dc) | descendants(db, dc)
        effects = []
        for e in db.query(REEffect).filter(REEffect.project_id == project_id, REEffect.superseded_at.is_(None),
                                           REEffect.dom_node_id.in_(related)).order_by(REEffect.effect_date):
            effects.append({"re_node_id": e.re_node_id, "re_name": names.get(e.re_node_id), "dimension": e.dimension,
                            "to_level": e.to_level, "date": e.effect_date.isoformat() if e.effect_date else None,
                            "on_node": e.dom_node_id, "covering": e.dom_node_id != dc})
        ind = indicators.get((dc, "roadmap", None))
        analyst_state = ind.current_value if ind and ind.current_value != "unknown" else None
        bud = indicators.get((dc, "budget", None))
        analyst_budget = bud.budget_projected if bud and bud.budget_projected is not None else None
        derived_budget_k = round((roll["totals"]["pending_build_budget"] + roll["totals"]["running_cost_per_year"]) / 1000, 1)
        out.append({
            "dc_node_id": dc, "label": labels[dc].label_en if dc in labels else dc,
            # per dimension: where the organisation stands today, and the target wanted by management
            "ppsd_current": {s: (indicators[(dc, "ppsd", s)].current_level if (dc, "ppsd", s) in indicators else None)
                             for s in RE_EFFECT_DIMENSIONS},
            "ppsd_commitment": {s: (indicators[(dc, "ppsd", s)].commitment_level if (dc, "ppsd", s) in indicators else None)
                                for s in RE_EFFECT_DIMENSIONS},
            # V75-7b: an anchor with natives has no level of its own — each native's levels
            "natives": _native_rows(nba.get(dc, []), changed_natives, native_levels),
            "window": roll["window"], "realizations": [{"re_node_id": e["re_node_id"], "re_name": e["re_name"],
                                                         "dc_action": e["dc_action"],
                                                         "lifecycle": e["plan"]["lifecycle"] if e["plan"] else None}
                                                        for e in roll["changing"]],
            "effects": effects,
            "roadmap": {"derived": derived_state, "analyst": analyst_state,
                        "shown": analyst_state or derived_state, "source": "analyst" if analyst_state else "derived",
                        "differs": bool(analyst_state and analyst_state != derived_state and derived_state != "unknown")},
            "budget": {"pending_build": roll["totals"]["pending_build_budget"],
                       "running_cost_per_year": roll["totals"]["running_cost_per_year"],
                       "derived_thousands": derived_budget_k, "analyst_thousands": analyst_budget,
                       "mixed_currencies": roll["mixed_currencies"],
                       "source": "analyst" if analyst_budget is not None else "derived"},
        })
    return out
