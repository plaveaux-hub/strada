"""
trajectory_service — the data of the Trajectory page (30 Nov 2026): paths, risks, timeline with milestones, costs.

Read only. It assembles what other services compute:
- capability paths: the stored sequence (the path chosen), and on request the possible paths computed side by side
  under other options (sequence_service.variants); the current level of every capability is the starting point;
- risks: the register (effective probability × impact, bands of the project scale), on a 5 × 5 grid and per
  capability;
- timeline: the realizations as planned (forecast, else baseline), their baseline when it differs, the critical
  path with dependencies honoured (critical_path_service), the major milestones and today;
- costs: the build budget of every planned realization spread evenly over its months, and its running cost spread
  over its horizon after delivery; committed (approved and later) and proposed are kept apart, never summed into one
  figure without saying so. Amounts in another currency than the main one are listed, not converted.

Nothing here writes; the human arbitrates (DOM-DL P1).
"""
from __future__ import annotations

from collections import Counter
from datetime import date
from typing import Optional

from sqlalchemy.orm import Session

from core.models import REPlan
from packages.diagnosis.services import risk_service as rsk
from packages.diagnosis.services import sequence_service as seq
from packages.matrices.services import critical_path_service as cps
from core.ai_json import safe_json_field

COMMITTED = ("approved", "in_delivery", "delivered", "effect_verified")
MAX_COST_MONTHS = 120


def _mi(d: date) -> int:
    return d.year * 12 + d.month - 1


def _ml(m: int) -> str:
    return f"{m // 12}-{m % 12 + 1:02d}"


# ── capability paths ──────────────────────────────────────────────────────────

def _path(waves: list, summary: dict, labels: dict, risks: dict) -> dict:
    rows: dict = {}
    for w in waves:
        for i in w["increments"]:
            r = rows.setdefault(i["dc"], {"dc": i["dc"], "label": i.get("label") or labels.get(i["dc"], i["dc"]),
                                          "now": i.get("attained_now") or "absent",
                                          "steps": [], "first": w["number"]})
            r["steps"].append({"wave": w["number"], "from": i["from"], "to": i["to"], "role": i.get("role"),
                               "start": i.get("start"), "end": i.get("end"), "months": i.get("months"),
                               "critical": bool(i.get("critical")), "required": i.get("required", True),
                               "late": (i.get("late") or {}).get("months_late"), "slack": i.get("slack")})
    for r in rows.values():
        r["risk"] = risks.get(r["dc"])
        r["target"] = any(s["role"] == "target" for s in r["steps"])
    ordered = sorted(rows.values(), key=lambda r: (r["first"], not r["target"], r["label"]))
    return {"waves": [{"number": w["number"], "start": w.get("start"), "end": w.get("end")} for w in waves],
            "rows": ordered,
            "chain": [{"dc": c["dc"], "to": c["to"], "wave": c["wave"]} for c in summary.get("critical_path", [])],
            "summary": {k: summary.get(k) for k in ("waves", "increments", "required", "deferrable", "capabilities",
                                                     "required_end", "start", "required_end_months", "cost",
                                                     "estimated", "not_estimated")},
            "late": summary.get("late", [])}


def _risk_by_dc(reg: dict) -> dict:
    out: dict = {}
    for it in reg["items"]:
        r = it["r"]
        if r.status == "open" and r.dc_anchor_id:
            best = out.get(r.dc_anchor_id)
            if not best or it["score"] > best["score"]:
                out[r.dc_anchor_id] = {"score": it["score"], "band": it["band"], "statement": r.statement[:160],
                                       "count": (best or {}).get("count", 0) + 1}
            else:
                best["count"] += 1
    return out


def paths(db: Session, project_id: int, *, with_variants: bool, labels: dict, risks: dict) -> dict:
    s = seq.latest(db, project_id)
    if not s:
        return {}
    out = {"chosen": {"label": "The path chosen (stored sequence)",
                      **_path(seq.waves(db, s.id), safe_json_field(s.summary, default={}), labels, risks)}}
    out["chosen"]["computed"] = s.created_at.strftime("%Y-%m-%d %H:%M") if s.created_at else None
    if with_variants:
        params = safe_json_field(s.params, default={})
        for v in seq.variants(db, project_id, capacity=params.get("capacity"), options=params.get("options")):
            if v["key"] == "chosen":
                v["label"] = "Recomputed now with the chosen options"
            res = v["result"]
            out[v["key"] if v["key"] != "chosen" else "now"] = {
                "label": v["label"], **_path(res["waves"], res["summary"], labels, risks)}
    return out


# ── timeline ──────────────────────────────────────────────────────────────────

def timeline(db: Session, project_id: int) -> dict:
    cp = cps.project_critical_path(db, project_id)
    crit = set(cp["honoured"]["critical"])
    res = []
    for r in cp["res"]:
        hs = cp["honoured"]["start"].get(str(r["id"]), r["s"])
        res.append({"id": r["id"], "name": r["name"], "subtype": r["subtype"], "lifecycle": r["lifecycle"],
                    "s": r["s"], "e": r["e"], "bs": r.get("baseline_s"), "be": r.get("baseline_e"),
                    "critical": r["id"] in crit, "honoured_s": hs, "shift": hs - r["s"]})
    res.sort(key=lambda r: (r["s"], r["e"], r["name"]))
    return {"res": res, "milestones": cp["milestones"], "unplanned": len(cp["unplanned"]), "today": cp["today"],
            "end": cp["honoured"]["end"], "plan_end": cp["plan_end"]}


# ── costs ─────────────────────────────────────────────────────────────────────

def costs(db: Session, project_id: int) -> dict:
    plans = db.query(REPlan).filter(REPlan.project_id == project_id, REPlan.lifecycle != "cancelled").all()
    with_money = [p for p in plans if p.build_budget is not None or p.running_cost is not None]
    if not with_money:
        return {"months": [], "currency": None, "other_currencies": [], "totals": {}, "missing": len(plans)}
    cur = Counter((p.currency or "").upper() for p in with_money).most_common(1)[0][0] or None
    other = sorted({(p.currency or "").upper() for p in with_money} - {cur or ""})
    flows: dict = {}
    missing_dates = 0
    for p in with_money:
        if (p.currency or "").upper() != (cur or ""):
            continue
        s, e = p.forecast_start or p.baseline_start, p.forecast_end or p.baseline_end
        if not (s and e):
            missing_dates += 1
            continue
        a, b = _mi(s), _mi(e)
        key = "build_committed" if p.lifecycle in COMMITTED else "build_proposed"
        if p.build_budget is not None:
            per = float(p.build_budget) / (b - a + 1)
            for m in range(a, b + 1):
                flows.setdefault(m, Counter())[key] += per
        if p.running_cost is not None and p.running_cost_years:
            n = p.running_cost_years * 12
            per = float(p.running_cost) / n
            for m in range(b + 1, b + 1 + n):
                flows.setdefault(m, Counter())["running"] += per
    if not flows:
        return {"months": [], "currency": cur, "other_currencies": other, "totals": {},
                "missing": missing_dates}
    lo, hi = min(flows), max(flows)
    hi = min(hi, lo + MAX_COST_MONTHS - 1)
    months, cum = [], 0.0
    totals = Counter()
    for m in range(lo, hi + 1):
        f = flows.get(m, Counter())
        row = {k: round(f.get(k, 0.0), 2) for k in ("build_committed", "build_proposed", "running")}
        cum += sum(row.values())
        totals.update(row)
        months.append({"m": m, "label": _ml(m), **row, "cumulative": round(cum, 2)})
    return {"months": months, "currency": cur, "other_currencies": other,
            "totals": {k: round(v, 2) for k, v in totals.items()}, "missing": missing_dates,
            "truncated": max(flows) > hi}


# ── risks ─────────────────────────────────────────────────────────────────────

def risks(reg: dict, labels: dict) -> dict:
    params = reg["params"]
    cells = []
    for row, I in enumerate(range(5, 0, -1)):
        for P in range(1, 6):
            cells.append({"P": P, "I": I, "n": reg["grid"][row][P - 1], "band": rsk.band(P * I, params)})
    top = sorted((it for it in reg["items"] if it["r"].status == "open"), key=lambda it: -it["score"])[:8]
    return {"cells": cells, "appetite": params["appetite"], "total_open": reg["total_open"],
            "top": [{"id": it["r"].id, "statement": it["r"].statement[:200], "P": it["P"], "I": it["I"],
                     "score": it["score"], "band": it["band"], "dc": it["r"].dc_anchor_id,
                     "dc_label": labels.get(it["r"].dc_anchor_id, it["r"].dc_anchor_id) if it["r"].dc_anchor_id else None,
                     "above": it["above_appetite"],
                     "due": it["r"].due_date.isoformat() if it["r"].due_date else None} for it in top]}


def build(db: Session, project_id: int, *, with_variants: bool = False, labels: Optional[dict] = None) -> dict:
    labels = labels or {}
    reg = rsk.register(db, project_id)
    by_dc = _risk_by_dc(reg)
    return {"paths": paths(db, project_id, with_variants=with_variants, labels=labels, risks=by_dc),
            "risks": risks(reg, labels), "timeline": timeline(db, project_id), "costs": costs(db, project_id),
            "today": _mi(date.today())}
