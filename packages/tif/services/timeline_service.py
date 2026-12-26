"""
packages/tif/services/timeline_service.py — the TIF timeline of one DC.

Everything is placed on the organisation's timeline (see IA Markdowns/CONTEXT-temporality.md):

* signals: a bar over the event or period they speak of (validity), a tick when they were written
  (statement), coloured by direction; planned signals are hatched, expired promises outlined,
  signals replaced by a newer document version faded from the day they were replaced;
* DC history: current-level and commitment changes on the day they are true (effective_on);
* collections: bands over the period each collection reads (what was written then);
* decision cases resting on the DC's signals or tensions, on the day they were taken;
* a line for today.

Geometry is computed here, in percent of the width, so the template draws plain positioned
elements (no chart library, no Jinja inside scripts).
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Optional

from sqlalchemy import or_
from sqlalchemy.orm import Session

from core import temporal

USABLE = ("validated", "reformulated")
DIMENSIONS = ("people", "process", "system", "data")


def _day(v) -> Optional[date]:
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, str):
        try:
            return date.fromisoformat(v[:10])
        except ValueError:
            return None
    return v


def dcs_with_signals(db: Session, project_id: int) -> list:
    """(unit key, label, dated signal count) for the DC selector, busiest first. V75-7b: an anchor with natives is
    replaced by its natives (key n:<id>, labelled with the native's name and its anchor)."""
    from core.models import Signal
    from packages.dc_dashboard.services import unit_service as us
    signals = (db.query(Signal)
               .filter(Signal.project_id == project_id, Signal.status.in_(USABLE),
                       or_(Signal.valid_from.isnot(None), Signal.valid_to.isnot(None)))
               .all())          # a signal attached to natives has no anchor of its own: its targets decide
    out = [(k, label, len(sigs)) for k, _a, label, sigs in us.group_signals(db, project_id, signals)]
    out.sort(key=lambda r: (-r[2], r[1]))
    return out


def _unit_signals(db: Session, project_id: int, key: str, native_id: Optional[int], anchors: list) -> list:
    """The usable signals that count for this unit (unit_service rule), by id."""
    from core.models import Signal
    from packages.dc_dashboard.services import unit_service as us
    if native_id is None:
        return (db.query(Signal).filter(Signal.project_id == project_id, Signal.dc_anchor_id == key,
                                        Signal.status.in_(USABLE)).order_by(Signal.id).all())
    from core.models import SignalDCTarget
    attached = db.query(SignalDCTarget.signal_id).filter(SignalDCTarget.target_type == "native",
                                                         SignalDCTarget.target_id == str(native_id))
    cand = (db.query(Signal).filter(Signal.project_id == project_id, Signal.status.in_(USABLE),
                                    or_(Signal.dc_anchor_id.in_(anchors), Signal.id.in_(attached)))
            .order_by(Signal.id).all())
    return us.signals_by_unit(db, project_id, cand).get(key, [])


def _pack(items: list) -> list:
    """Greedy interval packing: rows of non-overlapping items (each item has 'x0' and 'x1')."""
    rows: list = []
    for it in sorted(items, key=lambda i: (i["x0"], i["x1"])):
        for row in rows:
            if row[-1]["x1"] + 0.6 <= it["x0"]:
                row.append(it)
                break
        else:
            rows.append([it])
    return rows


def projected_events(db: Session, project_id: int, dc_anchor_id: str, scenario_id: int) -> Optional[dict]:
    """F-04 remainder: the levels a What-If scenario projects for this capability (computed on today's
    picture, nothing stored). Returns {"id", "name", "events": [...]} or None."""
    from packages.whatif.services import scenario_service as wsv
    from packages.whatif.services.state_service import anchor_key
    from packages.whatif.services import simulation_service as sim
    from packages.whatif.services.state_service import build_snapshot
    sc = wsv.get(db, project_id, scenario_id)
    if sc is None:
        return None
    # computed without touching the scenario (wsv.compute stamps last_computed_at: a write on a GET page)
    res = sim.run(build_snapshot(db, project_id), wsv.mutations_of(sc), wsv.checkpoints_of(sc))
    from packages.dc_dashboard.services.unit_service import native_id_of
    key = dc_anchor_id if native_id_of(dc_anchor_id) is not None else anchor_key(dc_anchor_id)
    evs = [e for e in res.get("events", []) if e.get("node") == key and e.get("date")]
    return {"id": sc.id, "name": sc.name, "events": evs}


def _projection_days(projection: Optional[dict]) -> list:
    return [d for d in (_day(e["date"]) for e in (projection or {}).get("events", [])) if d]


def _projected(projection: Optional[dict], x, today: date) -> Optional[dict]:
    if not projection:
        return None
    events = []
    for e in projection.get("events", []):
        d = _day(e["date"])
        if d:
            events.append({"x": x(d), "day": d.isoformat(), "dim": e["dimension"], "from": e["from"],
                           "level": e["level"], "re": e.get("re"), "assumption": bool(e.get("assumption")),
                           "past": d < today})
    return {"id": projection["id"], "name": projection["name"], "events": events}


def _tension_filter(key: str, nid: Optional[int], unit: dict):
    """A native's own tensions and those still on one of its anchors, not attached to a native; else the anchor's."""
    from sqlalchemy import and_
    from core.models import SignalTension
    if nid is None:
        return SignalTension.dc_anchor_id == key
    return or_(SignalTension.native_id == nid,
               and_(SignalTension.native_id.is_(None), SignalTension.dc_anchor_id.in_(unit["anchor_ids"])))


def build_dc_timeline(db: Session, project_id: int, dc_anchor_id: str, today: Optional[date] = None,
                      projection: Optional[dict] = None) -> dict:
    from core.models import (CollectionRun, DCStateHistory, DecisionCase,
                             SignalTension)
    from packages.dc_dashboard.services.state_service import history_day

    today = today or date.today()
    # V75-7b: the key may name a native DC (n:<id>) — its own signals, history and tensions
    from packages.tif.services.tif_agent_service import _resolve_unit
    unit = _resolve_unit(db, project_id, dc_anchor_id)
    nid = unit["native_id"]
    signals = _unit_signals(db, project_id, dc_anchor_id, nid, unit["anchor_ids"])
    dated, undated = [], 0
    for s in signals:
        iv = temporal.interval(s.valid_from, s.valid_to)
        if iv:
            dated.append((s, iv))
        else:
            undated += 1

    history = (db.query(DCStateHistory)
               .filter(DCStateHistory.project_id == project_id,
                       (DCStateHistory.native_id == nid) if nid is not None else (
                           DCStateHistory.dc_anchor_id == dc_anchor_id),
                       DCStateHistory.dimension.in_(("current_level", "commitment")))
               .all())
    tensions = (db.query(SignalTension)
                .filter(SignalTension.project_id == project_id, _tension_filter(dc_anchor_id, nid, unit),
                        SignalTension.status == "active").all())
    in_tension = {t.signal_a_id for t in tensions} | {t.signal_b_id for t in tensions if t.signal_b_id}
    sig_ids = [s.id for s in signals]
    cases = []
    if sig_ids or tensions:
        cases = (db.query(DecisionCase)
                 .filter(DecisionCase.project_id == project_id,
                         or_(DecisionCase.signal_id.in_(sig_ids or [-1]),
                             DecisionCase.tension_id.in_([t.id for t in tensions] or [-1])))
                 .all())
    collections = db.query(CollectionRun).filter(CollectionRun.project_id == project_id).all()

    # ── axis: whole years around everything, today included ──
    days = [today]
    for _s, (a, b) in dated:
        days += [d for d in (a, b) if d]
    for s, _iv in dated:
        sd = temporal.signal_stated_day(s)
        if sd:
            days.append(sd)
    days += [_day(history_day(h)) for h in history if history_day(h)]
    days += [_day(c.hitl_validated_at or c.created_at) for c in cases if (c.hitl_validated_at or c.created_at)]
    for c in collections:
        iv = temporal.interval(c.period_start, c.period_end)
        if iv:
            days += [d for d in iv if d]
    days += _projection_days(projection)
    start, end = date(min(days).year, 1, 1), date(max(days).year, 12, 31)
    span = (end - start).days or 1

    def x(d: Optional[date]) -> float:
        return round(min(100.0, max(0.0, ((d - start).days / span) * 100)), 2) if d else 0.0

    # ── signals, packed in rows per PPSD dimension ──
    by_dim: dict = {}
    for s, (a, b) in dated:
        x0 = x(a) if a else 0.0
        x1 = x(b) if b else 100.0
        point = a is not None and b is not None and a == b
        sup = temporal.period_bounds(s.superseded_on) if s.superseded_on else None
        item = {
            "id": s.id, "x0": x0, "x1": max(x1, x0 + (0.0 if point else 0.6)),
            "width": round(max(x1 - x0, 0.6), 2), "point": point,
            "open_start": a is None, "open_end": b is None,
            "x_stated": x(temporal.signal_stated_day(s)) if temporal.signal_stated_day(s) else None,
            "x_superseded": x(sup[0]) if sup else None,
            "direction": s.direction or "neutral",
            "planned": s.temporality == "planned",
            "expired": s.promise_state in ("expired_tension", "expired_no_effect_proposed", "expired_no_effect"),
            "superseded": s.temporal_status == "superseded",
            "tension": s.id in in_tension,
            "strong": bool(s.is_strong),
            "label": (s.final_desc or s.description or "")[:160],
            "about": temporal.label(s.valid_from, s.valid_to),
            "written": s.stated_on,
            "temporality": s.temporality,
            "position": temporal.position(s.valid_from, s.valid_to, today),
            "url": (f"/projects/{project_id}/documents/analysis/{s.analysis_run_id}/review#sig-{s.id}"
                    if s.analysis_run_id else f"/projects/{project_id}/documents"),
        }
        # Written outside the period it speaks of (a plan, a retrospective): a dotted link joins
        # the tick to the bar, and the row keeps room for it.
        xs = item["x_stated"]
        if xs is not None and (xs < item["x0"] or xs > item["x1"]):
            lo, hi = (xs, item["x0"]) if xs < item["x0"] else (item["x1"], xs)
            item["link_x"], item["link_w"] = lo, round(hi - lo, 2)
            item["x0"], item["x1"] = min(item["x0"], xs), max(item["x1"], xs)
            item["bar_x"] = x0
        else:
            item["link_x"] = item["link_w"] = None
            item["bar_x"] = x0
        dim = s.ppsd_dimension if s.ppsd_dimension in DIMENSIONS else "other"
        by_dim.setdefault(dim, []).append(item)
    lanes = [{"dimension": d, "rows": _pack(by_dim[d])} for d in (*DIMENSIONS, "other") if d in by_dim]

    # ── DC history (current level and commitment) ──
    hist = []
    for h in sorted(history, key=history_day):
        d = _day(history_day(h))
        hist.append({"x": x(d), "day": d.isoformat(), "kind": "target" if h.dimension == "commitment" else "current",
                     "sub": h.ppsd_sub or "", "old": h.previous_value or "—", "new": h.new_value or "—",
                     "effective": bool(h.effective_on)})

    cols = []
    for c in sorted(collections, key=lambda c: c.id):
        iv = temporal.interval(c.period_start, c.period_end)
        if not iv:
            continue
        a, b = iv
        x0, x1 = (x(a) if a else 0.0), (x(b) if b else 100.0)
        cols.append({"id": c.id, "label": c.period_label, "x0": x0, "width": round(max(x1 - x0, 0.6), 2),
                     "baseline": bool(c.is_baseline), "status": c.status})

    decisions = []
    for c in cases:
        d = _day(c.hitl_validated_at or c.created_at)
        decisions.append({"id": c.id, "x": x(d), "day": d.isoformat(), "title": c.title, "status": c.status,
                          "url": f"/projects/{project_id}/decisions/{c.id}"})

    return {
        "projection": _projected(projection, x, today),
        "dc_anchor_id": dc_anchor_id,
        "dc_label": unit["label"],
        "native_id": nid,
        "years": [{"year": y, "x": x(date(y, 1, 1))} for y in range(start.year, end.year + 1)],
        "x_today": x(today), "today": today.isoformat(),
        "lanes": lanes, "history": hist, "collections": cols, "decisions": decisions,
        "counts": {"signals": len(dated), "undated": undated, "tensions": len(tensions),
                   "planned": sum(1 for s, _ in dated if s.temporality == "planned"),
                   "superseded": sum(1 for s, _ in dated if s.temporal_status == "superseded")},
    }
