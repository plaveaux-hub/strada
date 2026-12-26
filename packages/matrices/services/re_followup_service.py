"""
re_followup_service — closing the loop on Realizations: verification of effects after delivery,
running-cost follow-up, and the portfolio view for the ExCom.

Rules:
  * An effect names the level a Realization brings a PPSD dimension of a capability to. It is
    verified against the capability's current level (where the organisation stands today, as
    assessed). The system shows what it observes and whether the expectation is met; the ANALYST
    records the verified level — the human value has the final word. A delivered RE becomes "effect verified" only when every current
    effect has been verified.
  * Running cost: the estimate (one amount over 3 or 5 years) is followed by actuals per calendar
    year. The year of delivery counts as a full year. Drift beyond the tolerance is flagged; when the
    horizon is over the estimate has to be renewed.
  * Everything here is arithmetic on human-entered values; nothing is written to a DC indicator.
"""
from __future__ import annotations
from core.timeutil import utcnow

from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Optional

from sqlalchemy.orm import Session

from core.models import (
    DCRELink, ProjectNode, REEffect, REPlan, RERunningCostActual, RE_EFFECT_LEVELS,
)
from . import re_effect_service, re_plan_service

RANK = {"absent": 0, "basic": 1, "on_par": 2, "leading": 3}
RUNNING_COST_TOLERANCE = 0.10          # drift above 10% of the expected cumulative amount is flagged
FRESH_DAYS = 92                        # a forecast updated within a quarter counts as fresh
DELIVERED = ("delivered", "effect_verified")


# ── effect verification ──────────────────────────────────────────────────────

def _observed(db: Session, effect: REEffect) -> dict:
    """Current level recorded for the effect's node on its dimension, else for the nodes below it:
    {node_id: level}. The current level is where the organisation stands today, as assessed.
    V75-7b: on an anchor with natives (no level of its own), the levels of the natives the realization changes
    (its native links with an action), else of every native of the anchor: {native name: level}."""
    from core.models.citizenship import DCStateIndicator
    natives = _effect_natives(db, effect)
    if natives:
        rows = db.query(DCStateIndicator).filter(
            DCStateIndicator.project_id == effect.project_id, DCStateIndicator.native_id.in_([n.id for n in natives]),
            DCStateIndicator.dimension == "ppsd", DCStateIndicator.ppsd_sub == effect.dimension).all()
        name = {n.id: n.name for n in natives}
        return {name[r.native_id]: r.current_level for r in rows if r.current_level in RANK}
    nodes = [effect.dom_node_id]
    below = sorted(re_effect_service.descendants(db, effect.dom_node_id))
    def read(ids):
        rows = db.query(DCStateIndicator).filter(
            DCStateIndicator.project_id == effect.project_id, DCStateIndicator.dc_anchor_id.in_(ids),
            DCStateIndicator.dimension == "ppsd", DCStateIndicator.ppsd_sub == effect.dimension).all()
        return {r.dc_anchor_id: r.current_level for r in rows if r.current_level in RANK}
    own = read(nodes)
    return own or (read(below) if below else {})


def _effect_natives(db: Session, effect: REEffect) -> list:
    """The natives an effect on an anchor reaches (SPEC-native-dc-review §6): those the realization changes,
    else every native of the anchor; [] for an anchor without natives."""
    from packages.dc_dashboard.services.unit_service import natives_by_anchor
    nba = natives_by_anchor(db, effect.project_id, [effect.dom_node_id]).get(effect.dom_node_id, [])
    if not nba:
        return []
    changed = {r[0] for r in db.query(DCRELink.native_id).filter(
        DCRELink.project_id == effect.project_id, DCRELink.re_node_id == effect.re_node_id,
        DCRELink.native_id.in_([n.id for n in nba]), DCRELink.dc_action.isnot(None)).all()}
    return [n for n in nba if n.id in changed] or nba


def assess_effect(db: Session, effect: REEffect) -> dict:
    """What the capability state says about an effect: met / partial / not_met / no_data.
    The effect is met on a node when its current level has reached the level the effect delivers."""
    obs = _observed(db, effect)
    exp = effect.to_level
    if not obs:
        return {"status": "no_data", "observed": obs, "expected": exp}
    if exp == "absent":
        ok = [n for n, v in obs.items() if v == "absent"]
    else:
        ok = [n for n, v in obs.items() if RANK[v] >= RANK[exp]]
    status = "met" if len(ok) == len(obs) else ("partial" if ok else "not_met")
    return {"status": status, "observed": obs, "expected": exp}


def verify_effect(db: Session, *, project_id: int, effect_id: int, user_id: Optional[int] = None,
                  verified_level: Optional[str] = None, note: Optional[str] = None) -> REEffect:
    e = db.get(REEffect, effect_id)
    if e is None or e.project_id != project_id or e.superseded_at is not None:
        raise ValueError("Effect not found.")
    plan = re_plan_service.get_plan(db, project_id=project_id, re_node_id=e.re_node_id)
    if plan is None or plan.lifecycle not in DELIVERED:
        raise ValueError("An effect can only be verified once its realization is delivered.")
    if verified_level not in (None, *RE_EFFECT_LEVELS):
        raise ValueError(f"Invalid level. Allowed: {RE_EFFECT_LEVELS}")
    if verified_level is None:
        obs = set(assess_effect(db, e)["observed"].values())
        if len(obs) != 1:
            raise ValueError("No single level can be read from the capability state: give the level you verified.")
        verified_level = obs.pop()
    e.verified_at, e.verified_by = utcnow(), user_id
    e.verified_level, e.verification_note = verified_level, (note or None)
    db.commit()
    return e


def verification_summary(db: Session, *, project_id: int, re_node_id: int) -> dict:
    rows = []
    for e in re_effect_service._current(db, project_id, re_node_id).order_by(REEffect.id):
        a = assess_effect(db, e)
        out = None
        if e.verified_at:
            out = "met" if (e.to_level == "absent" and e.verified_level == "absent") or \
                (e.to_level != "absent" and RANK[e.verified_level] >= RANK[e.to_level]) else "not_met"
        rows.append({"effect_id": e.id, "dom_node_id": e.dom_node_id, "dimension": e.dimension, "expected": e.to_level,
                     "observed": a["observed"], "system_view": a["status"],
                     "verified": ({"level": e.verified_level, "note": e.verification_note, "outcome": out}
                                  if e.verified_at else None)})
    return {"effects": rows, "all_verified": bool(rows) and all(r["verified"] for r in rows),
            "pending": sum(1 for r in rows if not r["verified"])}


# ── running cost follow-up ───────────────────────────────────────────────────

def record_running_cost_actual(db: Session, *, project_id: int, re_node_id: int, year: int, amount,
                               note: Optional[str] = None, user_id: Optional[int] = None) -> RERunningCostActual:
    plan = re_plan_service.get_plan(db, project_id=project_id, re_node_id=re_node_id)
    if plan is None or plan.lifecycle not in DELIVERED:
        raise ValueError("Running cost actuals are recorded for delivered realizations.")
    amount = Decimal(str(amount))
    if amount < 0:
        raise ValueError("An actual amount cannot be negative.")
    if not 1990 <= int(year) <= 2200:
        raise ValueError("Invalid year.")
    row = db.query(RERunningCostActual).filter(RERunningCostActual.re_node_id == re_node_id,
                                               RERunningCostActual.year == int(year)).first()
    if row is None:
        row = RERunningCostActual(project_id=project_id, re_node_id=re_node_id, year=int(year), amount=amount)
        db.add(row)
    row.amount, row.note, row.recorded_by, row.recorded_at = amount, note, user_id, utcnow()
    db.commit()
    return row


def _follow_up_one(db: Session, plan: REPlan, today: date) -> Optional[dict]:
    if plan.lifecycle not in DELIVERED or plan.running_cost is None or not plan.running_cost_years:
        return None
    start = plan.delivered_at.date() if plan.delivered_at else plan.forecast_end
    if start is None:
        return None
    annual = plan.running_cost / plan.running_cost_years
    elapsed = today.year - start.year + 1
    counted = max(0, min(plan.running_cost_years, elapsed))
    expected = annual * counted
    actuals = db.query(RERunningCostActual).filter(RERunningCostActual.re_node_id == plan.re_node_id).all()
    actual = sum((a.amount for a in actuals), Decimal("0"))
    drift = float((actual - expected) / expected) if expected else None
    if elapsed > plan.running_cost_years:
        status = "estimate_horizon_over"
    elif not actuals:
        status = "no_actuals"
    elif drift is not None and drift > RUNNING_COST_TOLERANCE:
        status = "over"
    else:
        status = "within"
    return {"re_node_id": plan.re_node_id, "currency": plan.currency, "annual_estimate": float(round(annual, 2)),
            "years_counted": counted, "expected_to_date": float(round(expected, 2)), "actual_to_date": float(actual),
            "drift_pct": round(drift * 100, 1) if drift is not None else None, "status": status,
            "estimate_source": plan.running_cost_source, "estimate_years": plan.running_cost_years,
            "last_actual_year": max((a.year for a in actuals), default=None)}


def running_cost_follow_up(db: Session, *, project_id: int, today: Optional[date] = None) -> list:
    today = today or date.today()
    names = {n.id: n.name for n in db.query(ProjectNode).filter(ProjectNode.project_id == project_id,
                                                                ProjectNode.level == "realization")}
    out = []
    for plan in db.query(REPlan).filter(REPlan.project_id == project_id):
        item = _follow_up_one(db, plan, today)
        if item:
            item["re_name"] = names.get(plan.re_node_id)
            out.append(item)
    return sorted(out, key=lambda x: x["re_name"] or "")


# ── ExCom portfolio ──────────────────────────────────────────────────────────

def portfolio(db: Session, *, project_id: int, today: Optional[date] = None) -> dict:
    """Realization portfolio for the ExCom, with the three success indicators of the proposal."""
    today = today or date.today()
    names = {n.id: n.name for n in db.query(ProjectNode).filter(ProjectNode.project_id == project_id,
                                                                ProjectNode.level == "realization")}
    plan_rows = db.query(REPlan).filter(REPlan.project_id == project_id).all()
    deps = {d["re_node_id"]: d for d in re_effect_service.dependency_report(db, project_id=project_id)}
    risky = {x["re_node_id"] for d in deps.values() for x in d["at_risk_dependents"]}
    follow = {f["re_node_id"]: f for f in running_cost_follow_up(db, project_id=project_id, today=today)}
    changing = db.query(DCRELink).filter(DCRELink.project_id == project_id, DCRELink.dc_node_id.isnot(None), DCRELink.dc_action.isnot(None)).all()
    dcs_by_re: dict = {}
    for l in changing:
        dcs_by_re.setdefault(l.re_node_id, set()).add(l.dc_node_id)

    effects_by_re = re_effect_service.current_effects_by_re(db, project_id)   # one query, not one per RE
    rows, by_lifecycle = [], {}
    pending_build: dict = {}
    running_year: dict = {}
    for p in plan_rows:
        by_lifecycle[p.lifecycle] = by_lifecycle.get(p.lifecycle, 0) + 1
        effects = effects_by_re.get(p.re_node_id, [])
        dep = deps.get(p.re_node_id)
        cur = p.currency or "?"
        if p.lifecycle != "cancelled":
            if p.build_budget is not None and p.lifecycle not in DELIVERED:
                pending_build[cur] = pending_build.get(cur, 0) + float(p.build_budget)
            if p.running_cost is not None and p.running_cost_years:
                running_year[cur] = running_year.get(cur, 0) + float(p.running_cost / p.running_cost_years)
        rows.append({
            "re_node_id": p.re_node_id, "re_name": names.get(p.re_node_id), "lifecycle": p.lifecycle,
            "window": {"start": p.forecast_start.isoformat() if p.forecast_start else None,
                       "end": p.forecast_end.isoformat() if p.forecast_end else None},
            "slippage": re_plan_service.slippage(p),
            "effective_tolerance_days": dep["effective_tolerance_days"] if dep else p.slippage_tolerance_days,
            "at_risk_by_dependency": p.re_node_id in risky,
            "currency": p.currency, "build_budget": float(p.build_budget) if p.build_budget is not None else None,
            "running_cost_per_year": (float(p.running_cost / p.running_cost_years)
                                      if p.running_cost is not None and p.running_cost_years else None),
            "dcs_changed": len(dcs_by_re.get(p.re_node_id, ())),
            "effects": {"declared": len(effects), "verified": sum(1 for e in effects if e.verified_at)},
            "running_cost_follow_up": follow.get(p.re_node_id, {}).get("status"),
        })

    # success indicators
    changed_dcs = {l.dc_node_id for l in changing}
    live_plans = {p.re_node_id for p in plan_rows if p.lifecycle != "cancelled"}
    with_effect = 0
    live_effect_nodes = {e.dom_node_id for re_id, effs in effects_by_re.items() if re_id in live_plans
                         for e in effs}
    for dc in changed_dcs:
        related = {dc} | re_effect_service.ancestors(db, dc) | re_effect_service.descendants(db, dc)
        if related & live_effect_nodes:
            with_effect += 1
    active = [p for p in plan_rows if p.lifecycle in ("approved", "in_delivery")]
    cutoff = datetime.combine(today, datetime.min.time()) - timedelta(days=FRESH_DAYS)
    fresh = [p for p in active if p.updated_at and p.updated_at >= cutoff]
    delivered = [p for p in plan_rows if p.lifecycle in DELIVERED]
    verified = [p for p in delivered if p.lifecycle == "effect_verified"]

    def share(a, b):
        return round(a / b, 3) if b else None
    return {
        "realizations": sorted(rows, key=lambda r: r["re_name"] or ""),
        "by_lifecycle": by_lifecycle,
        "budget": {"pending_build_by_currency": pending_build, "running_cost_per_year_by_currency": running_year},
        "indicators": {
            "dcs_changed": len(changed_dcs), "dcs_with_declared_effect": with_effect,
            "share_dcs_with_declared_effect": share(with_effect, len(changed_dcs)),
            "active_realizations": len(active), "forecast_updated_last_quarter": len(fresh),
            "share_forecast_fresh": share(len(fresh), len(active)),
            "delivered_realizations": len(delivered), "effect_verified": len(verified),
            "share_effect_verified": share(len(verified), len(delivered)),
        },
        "at_risk": [{"re_node_id": r["re_node_id"], "re_name": r["re_name"]} for r in rows if r["at_risk_by_dependency"]],
        "running_cost_alerts": [f for f in follow.values() if f["status"] in ("over", "estimate_horizon_over")],
    }
