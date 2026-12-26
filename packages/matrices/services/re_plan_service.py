"""
re_plan_service — plan data of a Realization (lifecycle, dates at a grain, budget, tolerance) and
the derived per-DC roadmap and budget figures.

Rules (decided with Pascal on 6 November 2026):
  * Each date carries its grain: month "2026-03", quarter "2026-Q3", year "2026", strategic period
    "SP1" (the company parameter ``org.strategic_period`` gives its start year and length).
    A start label covers the first day of its period, an end label the last day.
  * Before approval a change simply replaces the plan (history kept). Approval freezes the
    baseline; afterwards date changes are forecasts, so slippage stays measurable.
  * Build budget and running cost are separate. Running cost is one estimated amount over 3 or 5
    years with its source recorded; it keeps counting for a delivered RE.
  * Everything here is arithmetic on human-entered values. Nothing is written to a DC indicator.
"""
from __future__ import annotations
from core.timeutil import utcnow

import calendar
import json
import re
from datetime import date
from decimal import Decimal
from typing import Optional

from sqlalchemy.orm import Session
from core.ai_json import JSON_INVALID, safe_json_field

from core.models import (
    DCRELink, ProjectNode, REPlan, REPlanRevision,
    RE_LIFECYCLE, RE_PLAN_GRAINS, RE_PLAN_SOURCES,
)

STRATEGIC_SETTING = "org.strategic_period"
STRATEGIC_LENGTHS = (3, 5, 10)

# lifecycle → allowed next states
TRANSITIONS = {
    "proposed":        ("approved", "on_hold", "cancelled"),
    "approved":        ("in_delivery", "on_hold", "cancelled"),
    "in_delivery":     ("delivered", "on_hold", "cancelled"),
    "delivered":       ("effect_verified",),
    "effect_verified": (),
    "on_hold":         ("proposed", "approved", "in_delivery", "cancelled"),
    "cancelled":       (),
}
_FIELDS = ("lifecycle", "grain", "baseline_start_label", "baseline_end_label", "forecast_start_label",
           "forecast_end_label", "currency", "build_budget", "running_cost", "running_cost_years",
           "running_cost_source", "running_cost_note", "slippage_tolerance_days")


# ── strategic period (company parameter) ─────────────────────────────────────

def get_strategic_period(db: Session) -> Optional[dict]:
    from packages.settings.services.settings_service import get_setting
    raw = get_setting(db, tenant_id="default", key=STRATEGIC_SETTING, default="")
    data = safe_json_field(raw, default=JSON_INVALID)
    if not isinstance(data, dict):
        return None
    return data if data and data.get("start_year") and data.get("years") in STRATEGIC_LENGTHS else None


def set_strategic_period(db: Session, *, start_year: int, years: int, user_id: Optional[int] = None) -> dict:
    """Define the horizon of the enterprise's strategic plan, then re-derive the dates of every RE
    planned on a strategic period."""
    from packages.settings.services.settings_service import set_setting
    if years not in STRATEGIC_LENGTHS:
        raise ValueError(f"A strategic period lasts {STRATEGIC_LENGTHS} years.")
    if not 1990 <= int(start_year) <= 2200:
        raise ValueError("Invalid start year.")
    value = {"start_year": int(start_year), "years": years}
    set_setting(db, tenant_id="default", key=STRATEGIC_SETTING, value=json.dumps(value), category="general",
                description="Horizon of the enterprise strategic plan (start year, length in years)",
                updated_by=user_id)
    for plan in db.query(REPlan).filter(REPlan.grain == "strategic"):
        _derive_dates(plan, value)
    db.commit()
    return value


# ── periods ──────────────────────────────────────────────────────────────────

def parse_period(label: str, grain: str, *, end: bool, strategic: Optional[dict] = None) -> date:
    """First day (end=False) or last day (end=True) of the period a label designates."""
    label = (label or "").strip()
    try:
        if grain == "month":
            y, m = re.fullmatch(r"(\d{4})-(0[1-9]|1[0-2])", label).groups()
            y, m = int(y), int(m)
            return date(y, m, calendar.monthrange(y, m)[1] if end else 1)
        if grain == "quarter":
            y, q = re.fullmatch(r"(\d{4})-Q([1-4])", label).groups()
            y, q = int(y), int(q)
            m = q * 3 if end else q * 3 - 2
            return date(y, m, calendar.monthrange(y, m)[1] if end else 1)
        if grain == "year":
            y = int(re.fullmatch(r"(\d{4})", label).group(1))
            return date(y, 12, 31) if end else date(y, 1, 1)
        if grain == "strategic":
            if not strategic:
                raise ValueError("Define the strategic period (company parameter) first.")
            n = int(re.fullmatch(r"SP([1-9]\d?)", label).group(1))
            first = strategic["start_year"] + (n - 1) * strategic["years"]
            return date(first + strategic["years"] - 1, 12, 31) if end else date(first, 1, 1)
    except AttributeError:
        pass
    raise ValueError(f"'{label}' is not a valid {grain} label "
                     f"({ {'month': '2026-03', 'quarter': '2026-Q3', 'year': '2026', 'strategic': 'SP1'}.get(grain, '?') }).")


def _derive_dates(plan: REPlan, strategic: Optional[dict]) -> None:
    for prefix in ("baseline", "forecast"):
        s, e = getattr(plan, f"{prefix}_start_label"), getattr(plan, f"{prefix}_end_label")
        setattr(plan, f"{prefix}_start", parse_period(s, plan.grain, end=False, strategic=strategic) if s else None)
        setattr(plan, f"{prefix}_end", parse_period(e, plan.grain, end=True, strategic=strategic) if e else None)
        a, b = getattr(plan, f"{prefix}_start"), getattr(plan, f"{prefix}_end")
        if a and b and b < a:
            raise ValueError("The end of a plan cannot be before its start.")


# ── plan CRUD ────────────────────────────────────────────────────────────────

def get_plan(db: Session, *, project_id: int, re_node_id: int) -> Optional[REPlan]:
    return db.query(REPlan).filter(REPlan.project_id == project_id, REPlan.re_node_id == re_node_id).first()


def _snapshot(plan: REPlan) -> str:
    return json.dumps(serialize(plan), default=str, sort_keys=True)


def upsert_plan(db: Session, *, project_id: int, re_node_id: int, user_id: Optional[int] = None,
                source: str = "analyst", reason: Optional[str] = None,
                start: Optional[str] = None, end: Optional[str] = None, **fields) -> REPlan:
    """Create or change the plan of a RE.

    ``start``/``end`` are labels at the plan's grain. While the RE is proposed (or on hold without
    an approval) they replace baseline and forecast; once approved they only move the forecast.
    Other fields: grain, currency, build_budget, running_cost, running_cost_years,
    running_cost_source, running_cost_note, slippage_tolerance_days.
    """
    node = db.get(ProjectNode, re_node_id)
    if node is None or node.project_id != project_id or node.level != "realization":
        raise ValueError("Realization not found in this project.")
    if source not in RE_PLAN_SOURCES:
        raise ValueError(f"Invalid source '{source}'. Allowed: {RE_PLAN_SOURCES}")
    unknown = set(fields) - set(_FIELDS)
    if unknown:
        raise ValueError(f"Unknown plan field(s): {sorted(unknown)}")
    if "lifecycle" in fields:
        raise ValueError("Use transition() to change the lifecycle.")

    plan = get_plan(db, project_id=project_id, re_node_id=re_node_id)
    if plan is None:
        plan = REPlan(project_id=project_id, re_node_id=re_node_id, lifecycle="proposed")
        db.add(plan)
    if plan.lifecycle in ("cancelled", "effect_verified"):
        raise ValueError(f"A {plan.lifecycle.replace('_', ' ')} plan is closed.")

    if "grain" in fields and fields["grain"] not in (None, *RE_PLAN_GRAINS):
        raise ValueError(f"Invalid grain. Allowed: {RE_PLAN_GRAINS}")
    if fields.get("running_cost_years") not in (None, 3, 5) and "running_cost_years" in fields:
        raise ValueError("Running cost is estimated over 3 or 5 years.")
    if fields.get("running_cost_source") not in (None, *RE_PLAN_SOURCES) and "running_cost_source" in fields:
        raise ValueError(f"Invalid running cost source. Allowed: {RE_PLAN_SOURCES}")
    for k in ("build_budget", "running_cost"):
        if fields.get(k) is not None:
            fields[k] = Decimal(str(fields[k]))
            if fields[k] < 0:
                raise ValueError(f"{k} cannot be negative.")
    if fields.get("slippage_tolerance_days") is not None and int(fields["slippage_tolerance_days"]) < 0:
        raise ValueError("Slippage tolerance cannot be negative.")
    if fields.get("running_cost") is not None and not (fields.get("running_cost_years") or plan.running_cost_years):
        raise ValueError("Give the horizon (3 or 5 years) of the running cost estimate.")
    if fields.get("running_cost") is not None and not (fields.get("running_cost_source") or plan.running_cost_source):
        raise ValueError("Record the source of the running cost estimate.")
    grain_changed = "grain" in fields and fields["grain"] != plan.grain and plan.grain is not None
    for k, v in fields.items():
        setattr(plan, k, v)

    if start is not None or end is not None:
        given = {"start": start, "end": end}
        if plan.grain != "strategic":
            parsed = {}
            for k, v in given.items():
                if v:
                    p = label_grain(v)
                    if p is None:
                        raise ValueError(f"'{v}' is not a date label: use 2026, 2026-Q3 or 2026-03.")
                    parsed[k] = p
            if not plan.grain and parsed:          # no grain chosen: the finest one given
                plan.grain = min((p[0] for p in parsed.values()), key=lambda g: GRAIN_RANK[g])
            if plan.grain and parsed:              # any accepted spelling, expressed at the plan's grain
                for k, p in parsed.items():
                    if GRAIN_RANK[p[0]] > GRAIN_RANK[plan.grain] or p[0] == plan.grain:
                        given[k] = convert_label(p[1], plan.grain, end=(k == "end"))
                    else:
                        raise ValueError(f"'{given[k]}' is finer than the plan's grain ({plan.grain}): "
                                         f"change the grain first.")
        start, end = given["start"], given["end"]
        if not plan.grain:
            raise ValueError("Choose the grain (month, quarter, year, strategic) before giving dates.")
        approved = plan.approved_at is not None
        for label, which in ((start, "start"), (end, "end")):
            if label is None:
                continue
            if not approved:
                setattr(plan, f"baseline_{which}_label", label or None)
            setattr(plan, f"forecast_{which}_label", label or None)
    elif grain_changed:                            # grain changed: the old labels no longer fit
        for p in ("baseline", "forecast"):
            for w in ("start", "end"):
                setattr(plan, f"{p}_{w}_label", None)
    _derive_dates(plan, get_strategic_period(db))

    plan.updated_by = user_id
    db.flush()
    db.add(REPlanRevision(plan_id=plan.id, revised_by=user_id, source=source, reason=reason, snapshot=_snapshot(plan)))
    db.commit()
    return plan


GRAIN_RANK = {"month": 0, "quarter": 1, "year": 2}


def label_grain(label: str):
    """(grain, normalised label) of a period label, None if unreadable. Accepted spellings:
    year "2026", "FY2026"; quarter "2026-Q2", "2026 Q2", "2026Q2", "Q2 2026", "Q2-2026", "Q2/2026",
    "T2 2026" (French trimestre); month "2026-03", "2026/3", "03/2026", "03-2026"; a day
    ("2026-03-15", "15/03/2026") is read as its month."""
    s = re.sub(r"\s+", " ", (label or "").strip().upper())
    if not s:
        return None
    m = re.fullmatch(r"(?:FY ?)?(\d{4})", s)
    if m:
        return "year", m.group(1)
    m = re.fullmatch(r"(\d{4}) ?[-/ ]? ?[QT]([1-4])", s) or None
    if m:
        return "quarter", f"{m.group(1)}-Q{m.group(2)}"
    m = re.fullmatch(r"[QT]([1-4]) ?[-/ ]? ?(\d{4})", s)
    if m:
        return "quarter", f"{m.group(2)}-Q{m.group(1)}"
    for pat, yi, mi in ((r"(\d{4})[-/.](\d{1,2})", 1, 2), (r"(\d{1,2})[-/.](\d{4})", 2, 1),
                        (r"(\d{4})[-/.](\d{1,2})[-/.]\d{1,2}(?:[T ].*)?", 1, 2),
                        (r"\d{1,2}[-/.](\d{1,2})[-/.](\d{4})", 2, 1)):
        m = re.fullmatch(pat, s)
        if m and 1 <= int(m.group(mi)) <= 12:
            return "month", f"{m.group(yi)}-{int(m.group(mi)):02d}"
    return None


def convert_label(label: str, grain: str, *, end: bool) -> str:
    """A month, quarter or year label expressed at another of these grains (a start keeps the first
    sub-period, an end the last)."""
    g, s = label_grain(label)
    if g == grain:
        return s
    y = int(s[:4])
    if g == "month":
        mo = int(s[5:])
        return f"{y}-Q{(mo - 1) // 3 + 1}" if grain == "quarter" else str(y)
    if g == "quarter":
        q = int(s[-1])
        return f"{y}-{(q * 3 if end else q * 3 - 2):02d}" if grain == "month" else str(y)
    return (f"{y}-{12 if end else 1:02d}" if grain == "month" else f"{y}-Q{4 if end else 1}")


def set_dates_from_labels(db: Session, *, project_id: int, re_node_id: int, start: Optional[str],
                          end: Optional[str], user_id: Optional[int] = None, source: str = "analyst",
                          reason: Optional[str] = None) -> REPlan:
    """Dates typed elsewhere than the realization detail (Planning Gantt, roadmap discovery): they go
    into the plan, the only place the dates of a realization live. A label at another grain than the
    plan's is expressed at the plan's grain; a plan without a grain takes the finest one given."""
    given = {k: (v or "").strip() for k, v in (("start", start), ("end", end)) if v is not None}
    parsed = {}
    for k, v in given.items():
        if v:
            p = label_grain(v)
            if p is None:
                raise ValueError(f"'{v}' is not a date label: use 2026, 2026-Q3 or 2026-03.")
            parsed[k] = p
    plan = get_plan(db, project_id=project_id, re_node_id=re_node_id)
    grain = plan.grain if plan is not None and plan.grain else None
    if grain == "strategic":
        raise ValueError("This realization is planned in strategic periods: change its dates in its detail.")
    fields = {}
    if grain is None:
        if not parsed:
            return plan
        grain = min((p[0] for p in parsed.values()), key=lambda g: GRAIN_RANK[g])
        fields["grain"] = grain
    labels = {k: (convert_label(parsed[k][1], grain, end=(k == "end")) if k in parsed else "") for k in given}
    return upsert_plan(db, project_id=project_id, re_node_id=re_node_id, user_id=user_id, source=source,
                       reason=reason or "Dates changed in the Planning Gantt",
                       start=labels.get("start"), end=labels.get("end"), **fields)


def bar_months(plan: Optional[REPlan]) -> tuple:
    """("YYYY-MM", "YYYY-MM") the plan covers — forecast, else baseline — or (None, None)."""
    if plan is None:
        return None, None
    s = plan.forecast_start or plan.baseline_start
    e = plan.forecast_end or plan.baseline_end
    return (f"{s.year}-{s.month:02d}" if s else None, f"{e.year}-{e.month:02d}" if e else None)


def transition(db: Session, *, project_id: int, re_node_id: int, to: str, user_id: Optional[int] = None,
               reason: Optional[str] = None) -> REPlan:
    if to not in RE_LIFECYCLE:
        raise ValueError(f"Invalid lifecycle state. Allowed: {RE_LIFECYCLE}")
    plan = get_plan(db, project_id=project_id, re_node_id=re_node_id)
    if plan is None:
        raise ValueError("This realization has no plan yet.")
    if to not in TRANSITIONS[plan.lifecycle]:
        raise ValueError(f"A {plan.lifecycle.replace('_', ' ')} realization cannot become {to.replace('_', ' ')}.")
    if to == "approved" and plan.approved_at is None:
        if not (plan.forecast_start and plan.forecast_end):
            raise ValueError("Give start and end dates before approving: they become the baseline.")
        plan.baseline_start_label, plan.baseline_end_label = plan.forecast_start_label, plan.forecast_end_label
        plan.baseline_start, plan.baseline_end = plan.forecast_start, plan.forecast_end
        plan.approved_at, plan.approved_by = utcnow(), user_id
        from . import re_effect_service
        re_effect_service.freeze_baseline(db, project_id=project_id, re_node_id=re_node_id)
        from . import re_milestone_service
        re_milestone_service.freeze_baseline(db, project_id=project_id, re_node_id=re_node_id)
    if to == "delivered" and plan.delivered_at is None:
        plan.delivered_at = utcnow()
    if to == "effect_verified":
        from core.models import REEffect
        current = db.query(REEffect).filter(REEffect.project_id == project_id, REEffect.re_node_id == re_node_id,
                                            REEffect.superseded_at.is_(None)).all()
        if not current:
            raise ValueError("Declare the effects of this realization before verifying them.")
        if any(e.verified_at is None for e in current):
            raise ValueError("Every current effect must be verified against the capability state first.")
    plan.lifecycle = to
    plan.updated_by = user_id
    db.add(REPlanRevision(plan_id=plan.id, revised_by=user_id, source="analyst",
                          reason=reason or f"lifecycle → {to}", snapshot=_snapshot(plan)))
    db.commit()
    return plan


def revisions(db: Session, plan_id: int) -> list:
    rows = db.query(REPlanRevision).filter(REPlanRevision.plan_id == plan_id).order_by(REPlanRevision.id).all()
    return [{"id": r.id, "revised_at": r.revised_at.isoformat() if r.revised_at else None,
             "revised_by": r.revised_by, "source": r.source, "reason": r.reason, "snapshot": safe_json_field(r.snapshot, default={})}
            for r in rows]


# ── slippage ─────────────────────────────────────────────────────────────────

def slippage(plan: REPlan) -> dict:
    """Forecast end versus baseline end. Dependency-aware tolerance arrives with the effects (phase 2)."""
    if not (plan.baseline_end and plan.forecast_end):
        return {"days": None, "status": "no_baseline"}
    days = (plan.forecast_end - plan.baseline_end).days
    tol = plan.slippage_tolerance_days
    if days <= 0:
        status = "on_track"
    elif tol is not None and days <= tol:
        status = "within_tolerance"
    else:
        status = "over_tolerance" if tol is not None else "late_no_tolerance_declared"
    return {"days": days, "tolerance_days": tol, "status": status}


def serialize(plan: REPlan) -> dict:
    def num(x):
        return float(x) if x is not None else None
    return {
        "id": plan.id, "re_node_id": plan.re_node_id, "lifecycle": plan.lifecycle, "grain": plan.grain,
        "baseline": {"start": plan.baseline_start_label, "end": plan.baseline_end_label,
                     "start_date": plan.baseline_start.isoformat() if plan.baseline_start else None,
                     "end_date": plan.baseline_end.isoformat() if plan.baseline_end else None},
        "forecast": {"start": plan.forecast_start_label, "end": plan.forecast_end_label,
                     "start_date": plan.forecast_start.isoformat() if plan.forecast_start else None,
                     "end_date": plan.forecast_end.isoformat() if plan.forecast_end else None},
        "currency": plan.currency, "build_budget": num(plan.build_budget),
        "running_cost": num(plan.running_cost), "running_cost_years": plan.running_cost_years,
        "running_cost_source": plan.running_cost_source, "running_cost_note": plan.running_cost_note,
        "slippage_tolerance_days": plan.slippage_tolerance_days,
        "slippage": slippage(plan),
        "approved_at": plan.approved_at.isoformat() if plan.approved_at else None,
    }


# ── derived DC figures ───────────────────────────────────────────────────────

def dc_rollup(db: Session, *, project_id: int, dc_node_id: str) -> dict:
    """What is planned against one DC, with the provenance of every figure.

    Only REs that CHANGE the DC (a DC action on the link) carry budget and dates to it; a RE that
    merely relies on the DC is listed apart. A RE that changes several DCs splits its amounts
    between them by the share set on each link (F-01), the DCs without one splitting equally what is
    left (share and its source shown). Cancelled REs are listed but never counted. Build budget
    counts until delivery; running cost, spread over its horizon, keeps counting once delivered.
    """
    links = db.query(DCRELink).filter(DCRELink.project_id == project_id, DCRELink.dc_node_id == dc_node_id).all()
    out = {"dc_node_id": dc_node_id, "changing": [], "relying": [], "totals": {}, "window": None,
           "by_lifecycle": {}, "currencies": []}
    build = Decimal("0")
    running_year = Decimal("0")
    starts, ends = [], []
    currencies = set()
    for link in links:
        plan = get_plan(db, project_id=project_id, re_node_id=link.re_node_id)
        node = db.get(ProjectNode, link.re_node_id)
        entry = {"re_node_id": link.re_node_id, "re_name": node.name if node else None,
                 "reliance": link.reliance, "dc_action": link.dc_action,
                 "plan": serialize(plan) if plan else None}
        if not link.dc_action:
            if link.reliance:
                out["relying"].append(entry)
            continue
        from packages.matrices.services.dc_re_link_service import budget_shares
        share, share_source = budget_shares(db, project_id=project_id, re_node_id=link.re_node_id).get(
            dc_node_id, (Decimal(0), "equal"))
        entry["share"] = float(round(share, 4))
        entry["share_source"] = share_source
        out["changing"].append(entry)
        if not plan:
            continue
        out["by_lifecycle"][plan.lifecycle] = out["by_lifecycle"].get(plan.lifecycle, 0) + 1
        if plan.lifecycle == "cancelled":
            continue
        if plan.currency:
            currencies.add(plan.currency)
        if plan.build_budget is not None and plan.lifecycle not in ("delivered", "effect_verified"):
            build += plan.build_budget * share
        elif plan.build_budget is not None:
            entry["build_budget_spent_note"] = "delivered: build budget no longer pending"
        if plan.running_cost is not None and plan.running_cost_years:
            running_year += plan.running_cost / plan.running_cost_years * share
        if plan.forecast_start:
            starts.append(plan.forecast_start)
        if plan.forecast_end:
            ends.append(plan.forecast_end)
    out["totals"] = {"pending_build_budget": float(round(build, 2)),
                     "running_cost_per_year": float(round(running_year, 2))}
    out["currencies"] = sorted(currencies)
    out["mixed_currencies"] = len(currencies) > 1          # amounts are not converted: flagged, never summed silently
    if starts and ends:
        out["window"] = {"start": min(starts).isoformat(), "end": max(ends).isoformat()}
    return out


# ── F-01: contributive budget of a DC (allocated / committed / consumed) ─────

COMMITTED_LIFECYCLES = ("approved", "in_delivery", "delivered", "effect_verified", "on_hold")
CONSUMED_LIFECYCLES = ("delivered", "effect_verified")


def dc_budget_table(db: Session, *, project_id: int, dc_node_id: str) -> dict:
    """What the Realizations that change a DC contribute to its budget, by their share (F-01,
    decided 17 November 2026 — options 1 and 3: a share on each DC↔RE link, and this table).

    Build budget:  allocated = every RE not cancelled; committed = approved onwards (approved,
                   in delivery, on hold, delivered); consumed = delivered REs — there is no
                   "spent to date" figure by decision, a build budget counts as consumed at delivery.
    Running cost:  allocated and committed are per year (estimate over its horizon); consumed is
                   the running-cost actuals recorded to date for delivered REs.
    Amounts in different currencies are never summed together: one block per currency.
    """
    from core.models import RERunningCostActual
    from packages.matrices.services.dc_re_link_service import budget_shares

    def _blank():
        z = Decimal("0")
        return {"build": {"allocated": z, "committed": z, "consumed": z},
                "run": {"allocated": z, "committed": z, "consumed": z}}

    by_cur: dict = {}
    rows = []
    for link in (db.query(DCRELink)
                 .filter(DCRELink.project_id == project_id, DCRELink.dc_node_id == dc_node_id,
                         DCRELink.dc_action.isnot(None)).all()):
        node = db.get(ProjectNode, link.re_node_id)
        plan = get_plan(db, project_id=project_id, re_node_id=link.re_node_id)
        share, source = budget_shares(db, project_id=project_id, re_node_id=link.re_node_id).get(
            dc_node_id, (Decimal(0), "equal"))
        row = {"re_node_id": link.re_node_id, "re_name": node.name if node else None,
               "dc_action": link.dc_action, "share_pct": float(round(share * 100, 2)), "share_source": source,
               "lifecycle": plan.lifecycle if plan else None, "currency": plan.currency if plan else None,
               "build": None, "run_per_year": None, "run_actuals": None}
        rows.append(row)
        if not plan or plan.lifecycle == "cancelled":
            continue
        cur = plan.currency or "—"
        t = by_cur.setdefault(cur, _blank())
        committed = plan.lifecycle in COMMITTED_LIFECYCLES
        consumed = plan.lifecycle in CONSUMED_LIFECYCLES
        if plan.build_budget is not None:
            part = plan.build_budget * share
            row["build"] = float(round(part, 2))
            t["build"]["allocated"] += part
            if committed:
                t["build"]["committed"] += part
            if consumed:
                t["build"]["consumed"] += part
        if plan.running_cost is not None and plan.running_cost_years:
            part = plan.running_cost / plan.running_cost_years * share
            row["run_per_year"] = float(round(part, 2))
            t["run"]["allocated"] += part
            if committed:
                t["run"]["committed"] += part
        actuals = [a.amount for a in db.query(RERunningCostActual).filter(
            RERunningCostActual.project_id == project_id, RERunningCostActual.re_node_id == link.re_node_id).all()]
        if actuals:
            part = sum(actuals, Decimal(0)) * share
            row["run_actuals"] = float(round(part, 2))
            t["run"]["consumed"] += part

    totals = {cur: {k: {kk: float(round(vv, 2)) for kk, vv in v.items()} for k, v in t.items()}
              for cur, t in sorted(by_cur.items())}
    rows.sort(key=lambda r: (r["lifecycle"] == "cancelled", r["re_name"] or ""))
    return {"dc_node_id": dc_node_id, "totals": totals, "rows": rows, "mixed_currencies": len(totals) > 1}
