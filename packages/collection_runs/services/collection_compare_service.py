"""
collection_compare_service — T-02: compare the collections for one data capability (30 Nov 2026).

For each collection of the project (baseline first, then the incremental ones in their order), on one capability:
- the signals of that collection (rejected ones left out), split into reinforcement / degradation / other, and how many
  are new against the previous collection (no signal with the same canonical id or the same text before);
- the promises: the planned signals of the collection and what became of them (kept, expired with a tension,
  expired without effect, still open);
- the PPSD levels at the end of the collection (from the immutable DC state history: the last value recorded before
  the collection was closed, or now for an open one) and the dimensions that moved since the previous collection.

Read only. Nothing is inferred: every figure is a count of recorded rows.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy.orm import Session

from core.models import CollectionRun, DCStateHistory, Signal
from core.timeutil import utcnow

PPSD = ("people", "process", "system", "data")
RANK = {"absent": 0, "basic": 1, "on_par": 2, "leading": 3}


def _ordered(db: Session, project_id: int) -> list:
    runs = db.query(CollectionRun).filter(CollectionRun.project_id == project_id).all()
    return sorted(runs, key=lambda r: (not r.is_baseline, r.period_start or "", r.created_at or datetime.min, r.id))


def _levels_at(db: Session, project_id: int, dc: str, at: Optional[datetime]) -> dict:
    q = db.query(DCStateHistory).filter(DCStateHistory.project_id == project_id,
                                        DCStateHistory.dc_anchor_id == dc, DCStateHistory.dimension == "ppsd")
    if at is not None:
        q = q.filter(DCStateHistory.changed_at <= at)
    out = {}
    for h in q.order_by(DCStateHistory.changed_at, DCStateHistory.id):
        if h.ppsd_sub in PPSD:
            out[h.ppsd_sub] = h.new_value
    return out


def _key(s: Signal) -> str:
    return f"c{s.canonical_signal_id}" if s.canonical_signal_id else (s.description or "").strip().lower()[:200]


def compare(db: Session, project_id: int, dc: str) -> list:
    rows = []
    seen: set = set()
    prev_levels: dict = {}
    for run in _ordered(db, project_id):
        sigs = (db.query(Signal).filter(Signal.project_id == project_id, Signal.collection_run_id == run.id,
                                        Signal.dc_anchor_id == dc, Signal.status != "rejected").all())
        keys = {_key(s) for s in sigs}
        new = len(keys - seen)
        seen |= keys
        planned = [s for s in sigs if s.temporality == "planned"]
        promises = {"kept": 0, "expired_tension": 0, "expired_no_effect": 0, "open": 0}
        for s in planned:
            st = s.promise_state or ""
            if st == "kept":
                promises["kept"] += 1
            elif st == "expired_tension":
                promises["expired_tension"] += 1
            elif st.startswith("expired_no_effect"):
                promises["expired_no_effect"] += 1
            else:
                promises["open"] += 1
        levels = _levels_at(db, project_id, dc, run.closed_at if run.status == "closed" else utcnow())
        moved = {d: (prev_levels.get(d), levels.get(d)) for d in PPSD
                 if levels.get(d) and prev_levels.get(d) and levels.get(d) != prev_levels.get(d)}
        rows.append({"id": run.id, "label": run.period_label, "baseline": bool(run.is_baseline),
                     "period": " → ".join(x for x in (run.period_start, run.period_end) if x) or None,
                     "status": run.status, "signals": len(sigs), "new": new,
                     "reinforcement": sum(1 for s in sigs if s.direction == "reinforcement"),
                     "degradation": sum(1 for s in sigs if s.direction == "degradation"),
                     "promises": promises, "planned": len(planned), "levels": levels,
                     "moved": {d: {"from": a, "to": b, "up": RANK.get(b, 0) > RANK.get(a, 0)}
                               for d, (a, b) in moved.items()}})
        if levels:
            prev_levels = levels
    return rows
