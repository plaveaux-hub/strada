"""
The analyst's journey (REVIEW-analyst-journey-2026-12-14, R1–R9).

What waits for the analyst (inbox), what an arbitration just changed (consequences), what a corpus run changed
when its last signal is arbitrated (closure), the value of the work over a period (ledger), how fresh the evidence
is per capability (evidence map), and quality milestones.

Read-only: everything is computed from what STRADA already records. Nothing here scores or ranks people, and
nothing rewards volume — arbitration stays a judgement (DOM-DL P1). Units follow V75-7: an anchor without natives,
or a native (``n:<id>``).
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from statistics import median
from typing import Iterable, Optional

from sqlalchemy.orm import Session

from core.ai_json import safe_json_field

RANK = {"absent": 0, "basic": 1, "on_par": 2, "leading": 3}
ARBITRATED = ("validated", "reformulated", "rejected", "deferred", "set_aside")
KEPT = ("validated", "reformulated")
FRESH_DAYS, AGEING_DAYS = 90, 180
CONTRADICTION = (None, "contradiction")


# ── labels ───────────────────────────────────────────────────────────────────

def unit_labels(db: Session, project_id: int, keys: Iterable[str]) -> dict:
    """{unit key: label} — a native by its own name, an anchor by its DOM label."""
    from core.models import DCNative, DOMNode
    from packages.dc_dashboard.services.unit_service import native_id_of
    keys = [k for k in set(keys) if k]
    nat = [native_id_of(k) for k in keys if native_id_of(k) is not None]
    anchors = [k for k in keys if native_id_of(k) is None]
    out = {}
    if nat:
        out.update({f"n:{n.id}": n.name for n in db.query(DCNative).filter(DCNative.id.in_(nat)).all()})
    if anchors:
        out.update({n.id: n.label_en or n.id for n in db.query(DOMNode).filter(DOMNode.id.in_(anchors)).all()})
    return {k: out.get(k, k) for k in keys}


def _unit_of(row) -> Optional[str]:
    return f"n:{row.native_id}" if getattr(row, "native_id", None) is not None else row.dc_anchor_id


# ── chain: which business targets rely on a set of anchors ───────────────────

def business_targets_of(db: Session, project_id: int, anchors: Iterable[str]) -> dict:
    """{anchor: [business target names]} through BP → DC, CC → BP and BT → CC edges of the project."""
    from core.models import ProjectEdge, ProjectNode
    anchors = set(a for a in anchors if a)
    if not anchors:
        return {}
    edges = db.query(ProjectEdge).filter(ProjectEdge.project_id == project_id,
                                         ProjectEdge.matrix_type.in_(("IMP", "ICT"))).all()
    nodes = {str(n.id): n for n in db.query(ProjectNode).filter(ProjectNode.project_id == project_id).all()}
    bps_of_dc, ccs_of_bp, bts_of_cc = {}, {}, {}
    for e in edges:
        src, tgt = nodes.get(str(e.source_id)), nodes.get(str(e.target_id))
        if e.matrix_type == "IMP" and src and tgt:
            bts_of_cc.setdefault(str(tgt.id), set()).add(src.name)
        elif e.target_type == "dom_node" and src is not None:
            bps_of_dc.setdefault(e.target_id, set()).add(str(src.id))
        elif src and tgt and tgt.level == "business_process":
            ccs_of_bp.setdefault(str(tgt.id), set()).add(str(src.id))
    out = {}
    for a in anchors:
        bts = {bt for bp in bps_of_dc.get(a, ()) for cc in ccs_of_bp.get(bp, ()) for bt in bts_of_cc.get(cc, ())}
        out[a] = sorted(bts)
    return out


# ── R3: consequences of an arbitration ───────────────────────────────────────

def consequences(db: Session, project_id: int, sig, since: datetime) -> dict:
    """What the arbitration of ``sig`` changed, from the rows written since ``since``:
    {"levels": [...], "tensions": [...], "units": [...], "case_tension_id", "run": {...}}."""
    from core.models import DCStateHistory, SignalTension
    from packages.dc_dashboard.services import unit_service as us
    levels = []
    for h in (db.query(DCStateHistory).filter(DCStateHistory.project_id == project_id,
                                              DCStateHistory.changed_at >= since)
              .order_by(DCStateHistory.id).all()):
        ids = safe_json_field(h.signal_ids, default=[], expect_type=list)
        if ids and sig.id not in ids:
            continue
        levels.append({"unit": _unit_of(h), "component": h.ppsd_sub, "dimension": h.dimension,
                       "before": h.previous_value, "after": h.new_value,
                       "up": RANK.get(h.new_value or "", -1) > RANK.get(h.previous_value or "", -1)})
    tensions = []
    for t in (db.query(SignalTension).filter(SignalTension.project_id == project_id,
                                             SignalTension.detected_at >= since)
              .order_by(SignalTension.id).all()):
        if sig.id not in (t.signal_a_id, t.signal_b_id) and t.kind not in ("rupture_exposure", "enablement"):
            continue
        tensions.append({"id": t.id, "kind": t.kind or "contradiction", "unit": _unit_of(t),
                         "other": t.signal_b_id if t.signal_a_id == sig.id else t.signal_a_id,
                         "re_node_id": t.re_node_id})
    units = []
    if sig.status in KEPT:
        units = us.signal_unit_keys(sig, us.signal_targets_bulk(db, [sig.id]).get(sig.id),
                                    us.natives_by_anchor(db, project_id))
    labels = unit_labels(db, project_id, [x["unit"] for x in levels + tensions] + units)
    for x in levels + tensions:
        x["label"] = labels.get(x["unit"], x["unit"])
    case = next((t["id"] for t in tensions if t["kind"] in ("contradiction", "rupture")), None)
    return {"levels": levels, "tensions": tensions, "units": [labels.get(u, u) for u in units],
            "case_tension_id": case, "run": run_state(db, project_id, sig.analysis_run_id)}


def run_state(db: Session, project_id: int, run_id: Optional[int]) -> Optional[dict]:
    """{"id", "left", "total", "closed"} — a run is closed when none of its signals waits for arbitration."""
    from core.models import Signal
    if not run_id:
        return None
    rows = (db.query(Signal.status).filter(Signal.project_id == project_id, Signal.analysis_run_id == run_id,
                                           Signal.temporal_status != "superseded").all())
    left = sum(1 for (s,) in rows if s == "proposed")
    return {"id": run_id, "left": left, "total": len(rows), "closed": bool(rows) and left == 0}


# ── R4: closure report of a run ──────────────────────────────────────────────

def closure(db: Session, project_id: int, run_id: int) -> dict:
    """What a corpus run changed: arbitration counts, level changes and tensions its signals caused, the units it
    informed, the business targets more exposed (degradations) or better covered (reinforcements), and the time
    from arrival to arbitration of its documents."""
    from core.models import AnalysisRun, Signal
    from packages.dc_dashboard.services import unit_service as us
    run = db.query(AnalysisRun).filter(AnalysisRun.id == run_id, AnalysisRun.project_id == project_id).first()
    if run is None:
        return {}
    sigs = (db.query(Signal).filter(Signal.project_id == project_id, Signal.analysis_run_id == run_id,
                                    Signal.temporal_status != "superseded").all())
    ids = {s.id for s in sigs}
    counts = {}
    for s in sigs:
        counts[s.status] = counts.get(s.status, 0) + 1
    kept = [s for s in sigs if s.status in KEPT]
    nba = us.natives_by_anchor(db, project_id)
    by_unit = us.signals_by_unit(db, project_id, kept, nba)
    levels = _levels_of_signals(db, project_id, ids)
    more, better = _bt_effects(db, project_id, kept, nba)
    labels = unit_labels(db, project_id, list(by_unit) + [x["unit"] for x in levels])
    for x in levels:
        x["label"] = labels.get(x["unit"], x["unit"])
    return {"run": run, "counts": counts, "total": len(sigs), "left": counts.get("proposed", 0),
            "units": sorted(({"key": k, "label": labels.get(k, k), "n": len(v)} for k, v in by_unit.items()),
                            key=lambda u: (-u["n"], u["label"])),
            "levels": levels, "tensions": _tensions_of_signals(db, project_id, ids),
            "bt_more_exposed": more, "bt_better_covered": better, "lead_days": _lead_days(db, project_id, sigs)}


def _levels_of_signals(db: Session, project_id: int, ids: set) -> list:
    """Level changes whose journal row names one of these signals as its evidence."""
    from core.models import DCStateHistory
    out = []
    for h in db.query(DCStateHistory).filter(DCStateHistory.project_id == project_id,
                                             DCStateHistory.signal_ids.isnot(None)).all():
        if ids & set(safe_json_field(h.signal_ids, default=[], expect_type=list)):
            out.append({"unit": _unit_of(h), "component": h.ppsd_sub, "before": h.previous_value,
                        "after": h.new_value,
                        "up": RANK.get(h.new_value or "", -1) > RANK.get(h.previous_value or "", -1)})
    return out


def _tensions_of_signals(db: Session, project_id: int, ids: set) -> dict:
    """{kind: [tension ids]} of the tensions one of these signals takes part in."""
    from core.models import SignalTension
    out = {}
    if ids:
        for t in db.query(SignalTension).filter(SignalTension.project_id == project_id).all():
            if t.signal_a_id in ids or t.signal_b_id in ids:
                out.setdefault(t.kind or "contradiction", []).append(t.id)
    return out


def _bt_effects(db: Session, project_id: int, kept: list, nba: dict) -> tuple:
    """(business targets more exposed, better covered) through the anchors the kept signals bear on."""
    from packages.dc_dashboard.services import unit_service as us
    stored = us.signal_targets_bulk(db, [s.id for s in kept])
    degr = {a for s in kept if s.direction == "degradation" for a in _anchors(s, nba, stored)}
    reinf = {a for s in kept if s.direction == "reinforcement" for a in _anchors(s, nba, stored)}
    bts = business_targets_of(db, project_id, degr | reinf)
    more = sorted({b for a in degr for b in bts.get(a, [])})
    better = sorted({b for a in reinf for b in bts.get(a, [])} - set(more))
    return more, better


def _lead_days(db: Session, project_id: int, sigs: list) -> Optional[float]:
    """Median days from the arrival of a signal's first source document to its arbitration (arrival journal)."""
    from core.models import IngestionEvent
    docs_of = {s.id: safe_json_field(s.source_document_ids, default=[], expect_type=list) for s in sigs}
    doc_ids = {d for v in docs_of.values() for d in v}
    received = {}
    if doc_ids:
        for d, at in (db.query(IngestionEvent.document_id, IngestionEvent.occurred_at)
                      .filter(IngestionEvent.project_id == project_id, IngestionEvent.event == "received",
                              IngestionEvent.document_id.in_(list(doc_ids))).all()):
            if at and (d not in received or at < received[d]):
                received[d] = at
    lead = []
    for s in sigs:
        starts = [received[d] for d in docs_of[s.id] if d in received]
        if s.status in ARBITRATED and s.reviewed_at and starts:
            lead.append(max(0.0, (s.reviewed_at - min(starts)).total_seconds() / 86400))
    return round(median(lead), 1) if lead else None


def _anchors(sig, nba: dict, stored: dict) -> set:
    """The anchors a signal bears on (a native-attached signal: the anchors of its natives)."""
    from packages.dc_dashboard.services import unit_service as us
    anchor_of = {us.native_key(n.id): a for a, lst in nba.items() for n in lst}
    return {anchor_of.get(k, k) for k in us.signal_unit_keys(sig, stored.get(sig.id), nba)}


# ── R1 / R5: what waits for the analyst ──────────────────────────────────────

def inbox(db: Session, project_id: int, today: Optional[date] = None) -> dict:
    """One queue across runs: proposed signals, active contradictions, ruptures, overdue recoveries and expired
    promises, decision cases waiting for arbitration (options ready) and open drifts."""
    from core.models import AnalysisRun, DecisionCase, Signal, SignalTension
    from packages.dc_dashboard.services import unit_service as us
    today = today or date.today()
    sigs = (db.query(Signal).filter(Signal.project_id == project_id, Signal.status == "proposed",
                                    Signal.temporal_status != "superseded")
            .order_by(Signal.analysis_run_id.desc(), Signal.id).limit(300).all())
    runs = {r.id: r for r in db.query(AnalysisRun).filter(AnalysisRun.project_id == project_id).all()}
    nba = us.natives_by_anchor(db, project_id)
    stored = us.signal_targets_bulk(db, [s.id for s in sigs])
    keys = {s.id: us.signal_unit_keys(s, stored.get(s.id), nba) for s in sigs}
    tensions = (db.query(SignalTension).filter(SignalTension.project_id == project_id,
                                               SignalTension.status == "active").order_by(SignalTension.id.desc()).all())
    labels = unit_labels(db, project_id, [k for v in keys.values() for k in v] + [_unit_of(t) for t in tensions])
    alignment = _alignment(db, project_id, runs)
    to_align = {i for a in alignment for i in a["to_align"]}
    signals = [{"id": s.id, "run_id": s.analysis_run_id,
                "run": (runs[s.analysis_run_id].label or f"#{runs[s.analysis_run_id].run_number}")
                if s.analysis_run_id in runs else "",
                "units": [labels.get(k, k) for k in keys[s.id]] or [s.proposed_name or "—"],
                "dimension": s.ppsd_dimension or "", "direction": s.direction or "uncertain",
                "description": (s.description or "")[:220], "dated": bool(s.valid_from or s.valid_to or s.stated_on),
                "to_align": s.id in to_align}
               for s in sigs]
    contradictions, ruptures, overdue = _sort_tensions(tensions, labels, today)
    cases = (db.query(DecisionCase).filter(DecisionCase.project_id == project_id,
                                           DecisionCase.status == "options_ready")
             .order_by(DecisionCase.id.desc()).all())
    return {"signals": signals, "alignment": alignment, "contradictions": contradictions, "ruptures": ruptures, "overdue": overdue,
            "cases": [{"id": c.id, "title": c.title, "severity": c.severity} for c in cases],
            "total": len(signals) + len(contradictions) + len(ruptures) + len(overdue) + len(cases)}


def scope_signals(db: Session, project_id: int, box: dict, user_id: Optional[int], scope: str = "") -> dict:
    """V75-9: route the inbox's signals by DC attribution (Admin Workspace). ``mine``: signals on a DC assigned to
    the user; ``to_assign``: on a DC nobody holds (the project admin's queue); ``all``. Default: mine + to assign
    when the user holds DCs, else all. Adds ``scope``, ``scopes`` (counts) and filters ``signals`` in place."""
    from core.models import DCNative, DOMActivation, Signal
    from packages.projects.services.setup_service import signal_holders
    ids = [s["id"] for s in box["signals"]]
    holders = signal_holders(db, project_id, ids)
    mine = {i for i, h in holders.items() if user_id in h}
    free = {i for i, h in holders.items() if not h}
    held = bool(user_id) and (
        db.query(DOMActivation.id).filter(DOMActivation.project_id == project_id, DOMActivation.active.is_(True),
                                          DOMActivation.assigned_to == user_id).first() is not None
        or db.query(DCNative.id).filter(DCNative.project_id == project_id,
                                        DCNative.assigned_to == user_id).first() is not None)
    scope = scope if scope in ("mine", "to_assign", "all") else ("mine" if held else "all")
    keep = {"mine": mine | free, "to_assign": free, "all": set(ids)}[scope]
    box["scopes"] = {"mine": len(mine), "to_assign": len(free), "all": len(ids)}
    ages = dict(db.query(Signal.id, Signal.created_at).filter(Signal.id.in_(list(keep))).all()) if keep else {}
    from core.timeutil import utcnow
    now = utcnow()
    box["stale"] = sum(1 for c in ages.values() if c and (now - c).days > STALE_DAYS)
    box["scope"] = scope
    box["signals"] = [s for s in box["signals"] if s["id"] in keep]
    return box


STALE_DAYS = 7


def backlog_by_holder(db: Session, project_id: int, now=None) -> list:
    """V75-9: the signals waiting for arbitration per DC holder (Admin Workspace), with how many wait for more than
    STALE_DAYS days and the age of the oldest; one row "nobody" for DCs without holder. Without it, a continuous
    flow piles up unseen. Sorted by the oldest first."""
    from core.models import Signal, User
    from core.timeutil import utcnow
    from packages.projects.services.setup_service import signal_holders
    now = now or utcnow()
    waiting = (db.query(Signal.id, Signal.created_at)
               .filter(Signal.project_id == project_id, Signal.status == "proposed",
                       Signal.temporal_status != "superseded").all())
    holders = signal_holders(db, project_id, [i for i, _ in waiting])
    rows: dict = {}
    for sid, created in waiting:
        age = (now - created).days if created else 0
        for holder in holders.get(sid) or {None}:
            r = rows.setdefault(holder, {"user_id": holder, "waiting": 0, "stale": 0, "oldest_days": 0})
            r["waiting"] += 1
            r["stale"] += age > STALE_DAYS
            r["oldest_days"] = max(r["oldest_days"], age)
    names = {u.id: u.display_name or u.username for u in
             db.query(User).filter(User.id.in_([k for k in rows if k])).all()} if rows else {}
    for r in rows.values():
        r["name"] = names.get(r["user_id"], "")
    return sorted(rows.values(), key=lambda r: -r["oldest_days"])


def _sort_tensions(tensions: list, labels: dict, today: date) -> tuple:
    """(contradictions, ruptures, overdue recoveries and expired promises) rows of the inbox."""
    contradictions, ruptures, overdue = [], [], []
    for t in tensions:
        row = {"id": t.id, "kind": t.kind or "contradiction", "label": labels.get(_unit_of(t), _unit_of(t)),
               "reason": (t.reason or "")[:200], "severity": t.severity, "since": t.detected_at,
               "expected": t.expected_recovery_on}
        if row["kind"] == "contradiction":
            contradictions.append(row)
        elif row["kind"] == "expired_promise" or (row["kind"] == "rupture" and t.expected_recovery_on
                                                  and str(t.expected_recovery_on)[:10] < today.isoformat()):
            overdue.append(row)
        elif row["kind"] == "rupture":
            ruptures.append(row)
    return contradictions, ruptures, overdue


def _alignment(db: Session, project_id: int, runs: dict) -> list:
    """The hand-over state of each run with signals to arbitrate, newest first (anchor_check_service)."""
    from packages.documents.services.anchor_check_service import alignment_by_run
    out = []
    for run_id, a in sorted(alignment_by_run(db, project_id).items(), key=lambda kv: -(kv[0] or 0)):
        run = runs.get(run_id)
        out.append(dict(a, id=run_id, run=(run.label or f"#{run.run_number}") if run else f"#{run_id}"))
    return out


# ── R7: the value of the work over a period ──────────────────────────────────

def value_ledger(db: Session, project_id: int, since: date, until: date) -> dict:
    """What the Data Office's work produced between two dates, each figure with the items behind it."""
    from core.models import IngestionEvent, Signal
    lo = datetime.combine(since, datetime.min.time())
    hi = datetime.combine(until, datetime.min.time()) + timedelta(days=1)
    received = (db.query(IngestionEvent).filter(IngestionEvent.project_id == project_id,
                                                IngestionEvent.event == "received",
                                                IngestionEvent.occurred_at >= lo, IngestionEvent.occurred_at < hi)
                .count())
    reviewed = (db.query(Signal).filter(Signal.project_id == project_id, Signal.reviewed_at >= lo,
                                        Signal.reviewed_at < hi).all())
    by_status = {}
    for s in reviewed:
        by_status[s.status] = by_status.get(s.status, 0) + 1
    reviews = [max(0.0, (s.reviewed_at - s.created_at).total_seconds() / 86400) for s in reviewed
               if s.created_at and s.status in ARBITRATED]
    ups, downs = _levels_moved(db, project_id, lo, hi)
    out = {
        "since": since, "until": until, "received": received, "arbitrated": len(reviewed), "by_status": by_status,
        "kept_share": _share(sum(by_status.get(s, 0) for s in KEPT),
                             sum(by_status.get(s, 0) for s in ("validated", "reformulated", "rejected"))),
        "levels_up": ups, "levels_down": downs,
        "median_days_to_arbitrate": round(median(reviews), 1) if reviews else None,
        "early_warning_days": _early_warning(db, project_id, downs),
    }
    out.update(_tension_figures(db, project_id, lo, hi))
    out.update(_case_figures(db, project_id, lo, hi))
    return out


def _levels_moved(db: Session, project_id: int, lo: datetime, hi: datetime) -> tuple:
    """(raised, lowered) current levels over the period — rows with the unit, component, levels and date."""
    from core.models import DCStateHistory
    hist = (db.query(DCStateHistory).filter(DCStateHistory.project_id == project_id,
                                            DCStateHistory.dimension == "current_level",
                                            DCStateHistory.changed_at >= lo, DCStateHistory.changed_at < hi)
            .order_by(DCStateHistory.changed_at).all())
    labels = unit_labels(db, project_id, [_unit_of(h) for h in hist])
    ups, downs = [], []
    for h in hist:
        before, after = RANK.get(h.previous_value or "", -1), RANK.get(h.new_value or "", -1)
        row = {"unit": labels.get(_unit_of(h), _unit_of(h)), "unit_key": _unit_of(h), "component": h.ppsd_sub,
               "before": h.previous_value, "after": h.new_value, "on": h.changed_at}
        if after > before >= 0:
            ups.append(row)
        elif 0 <= after < before:
            downs.append(row)
    return ups, downs


def _tension_figures(db: Session, project_id: int, lo: datetime, hi: datetime) -> dict:
    from core.models import SignalTension
    tens = db.query(SignalTension).filter(SignalTension.project_id == project_id).all()
    settled = [t for t in tens if (t.kind in CONTRADICTION) and t.resolved_at and lo <= t.resolved_at < hi]
    opened = [t for t in tens if t.detected_at and lo <= t.detected_at < hi]
    return {"tensions_opened": _count_kinds(opened), "contradictions_settled": len(settled),
            "settled_with_reason": sum(1 for t in settled if (t.resolution_note or "").strip())}


def _case_figures(db: Session, project_id: int, lo: datetime, hi: datetime) -> dict:
    """Decision cases opened over the period from a signal or a contradiction, and the business targets reached
    through the capabilities they act on."""
    from core.models import DecisionCase
    cases = (db.query(DecisionCase).filter(DecisionCase.project_id == project_id, DecisionCase.created_at >= lo,
                                           DecisionCase.created_at < hi).all())
    evidence_cases = [c for c in cases if c.signal_id or c.tension_id]
    anchors = _case_anchors(db, project_id, evidence_cases)
    bts = business_targets_of(db, project_id, {a for v in anchors.values() for a in v})
    return {"cases": [{"id": c.id, "title": c.title, "status": c.status,
                       "from": "tension" if c.tension_id else "signal"} for c in evidence_cases],
            "cases_total": len(cases),
            "bt_protected": sorted({b for v in anchors.values() for a in v for b in bts.get(a, [])})}


def _share(num: int, den: int) -> Optional[int]:
    return round(100 * num / den) if den else None


def _count_kinds(tensions: list) -> dict:
    out = {}
    for t in tensions:
        k = t.kind or "contradiction"
        out[k] = out.get(k, 0) + 1
    return out


def _case_anchors(db: Session, project_id: int, cases: list) -> dict:
    """{case id: {anchor}} — through the signal or the tension behind each case."""
    from core.models import Signal, SignalTension
    from packages.dc_dashboard.services import unit_service as us
    nba = us.natives_by_anchor(db, project_id)
    anchor_of = {us.native_key(n.id): a for a, lst in nba.items() for n in lst}
    out = {}
    for c in cases:
        anchors = set()
        if c.tension_id:
            t = db.get(SignalTension, c.tension_id)
            if t is not None and t.dc_anchor_id:
                anchors.add(t.dc_anchor_id)
        if c.signal_id:
            s = db.get(Signal, c.signal_id)
            if s is not None:
                for k in us.signal_unit_keys(s, us.signal_targets_bulk(db, [s.id]).get(s.id), nba):
                    anchors.add(anchor_of.get(k, k))
        out[c.id] = anchors
    return out


def _early_warning(db: Session, project_id: int, downs: list) -> Optional[float]:
    """Median days between the first validated degradation signal on a unit and a later drop of its level —
    how early the evidence saw what the levels showed. None when there is nothing to measure."""
    from core.models import Signal
    from packages.dc_dashboard.services import unit_service as us
    if not downs:
        return None
    sigs = (db.query(Signal).filter(Signal.project_id == project_id, Signal.status.in_(KEPT),
                                    Signal.direction == "degradation").all())
    by_unit = us.signals_by_unit(db, project_id, sigs)
    gaps = []
    for h in downs:
        before = [s.created_at for s in by_unit.get(h["unit_key"], []) if s.created_at and s.created_at <= h["on"]
                  and (h["on"] - s.created_at).days <= 365]
        if before:
            gaps.append((h["on"] - min(before)).total_seconds() / 86400)
    return round(median(gaps), 1) if gaps else None


# ── R8: evidence map ─────────────────────────────────────────────────────────

def evidence_map(db: Session, project_id: int, today: Optional[date] = None) -> dict:
    """Per unit of the activated anchors: validated signals, distinct source documents, last evidence date, open
    contradictions, and a freshness band (fresh < 90 days, ageing < 180, stale, none) — the blind spots to explore."""
    from core.models import DOMActivation, DOMNode, Signal, SignalTension
    from packages.dc_dashboard.services import unit_service as us
    today = today or date.today()
    anchors = [a for (a,) in db.query(DOMActivation.dom_node_id).filter(DOMActivation.project_id == project_id,
                                                                        DOMActivation.active == True).all()]  # noqa: E712
    nba = us.natives_by_anchor(db, project_id, anchors)
    unit_list = us.units(db, project_id, sorted(anchors), nba)
    sigs = (db.query(Signal).filter(Signal.project_id == project_id, Signal.status.in_(KEPT),
                                    Signal.temporal_status != "superseded").all())
    by_unit = us.signals_by_unit(db, project_id, sigs, nba)
    open_t = {}
    for t in db.query(SignalTension).filter(SignalTension.project_id == project_id,
                                            SignalTension.status == "active").all():
        if t.kind in CONTRADICTION:
            k = _unit_of(t)
            open_t[k] = open_t.get(k, 0) + 1
    nodes = {n.id: n for n in db.query(DOMNode).filter(DOMNode.id.in_(anchors)).all()} if anchors else {}
    cells, bands = [], {"fresh": 0, "ageing": 0, "stale": 0, "none": 0}
    for u in unit_list:
        lst = by_unit.get(u["key"], [])
        last = max((s.reviewed_at or s.created_at for s in lst if (s.reviewed_at or s.created_at)), default=None)
        docs = {d for s in lst for d in safe_json_field(s.source_document_ids, default=[], expect_type=list)}
        age = (today - last.date()).days if last else None
        band = "none" if age is None else "fresh" if age < FRESH_DAYS else "ageing" if age < AGEING_DAYS else "stale"
        bands[band] += 1
        anchor = u["anchor_ids"][0]
        node = nodes.get(anchor)
        cells.append({"key": u["key"], "kind": u["kind"], "anchor": anchor,
                      "label": u["label"] if u["kind"] == "native" else (node.label_en if node else anchor),
                      "anchor_label": node.label_en if node else anchor, "macro": anchor.split(".")[0],
                      "signals": len(lst), "sources": len(docs), "last": last, "age": age, "band": band,
                      "open": open_t.get(u["key"], 0)})
    groups = {}
    for c in cells:
        groups.setdefault(c["macro"], []).append(c)
    return {"groups": groups, "bands": bands, "total": len(cells),
            "covered_share": _share(bands["fresh"], len(cells))}


# ── R9: quality milestones ───────────────────────────────────────────────────

def milestones(db: Session, project_id: int, emap: Optional[dict] = None) -> list:
    """Milestones of closure, resolution, evidence and calibration for the project — never per person, never on
    volume alone. Each: {"key", "reached", "value", "target"}."""
    from sqlalchemy import text
    from core.models import DecisionCase, Signal, SignalTension
    runs = {}
    for run_id, status in (db.query(Signal.analysis_run_id, Signal.status)
                           .filter(Signal.project_id == project_id, Signal.analysis_run_id.isnot(None),
                                   Signal.temporal_status != "superseded").all()):
        runs.setdefault(run_id, []).append(status)
    closed = sum(1 for v in runs.values() if v and "proposed" not in v)
    settled = (db.query(SignalTension).filter(SignalTension.project_id == project_id,
                                              SignalTension.status == "resolved",
                                              SignalTension.resolution_note.isnot(None)).all())
    settled = [t for t in settled if (t.resolution_note or "").strip() and t.kind in CONTRADICTION]
    from_evidence = (db.query(DecisionCase).filter(DecisionCase.project_id == project_id)
                     .filter((DecisionCase.signal_id.isnot(None)) | (DecisionCase.tension_id.isnot(None))).count())
    emap = emap or evidence_map(db, project_id)
    kept = total = 0
    from sqlalchemy import inspect
    if "signal_calibration_log" in inspect(db.get_bind()).get_table_names():
        for decision, n in db.execute(text("SELECT decision, COUNT(*) FROM signal_calibration_log "
                                           "WHERE project_id = :p GROUP BY decision"), {"p": project_id}).fetchall():
            if decision in ("validated", "reformulated", "rejected"):
                total += n
                kept += n if decision == "validated" else 0
    calib = _share(kept, total) if total >= 30 else None
    cov = emap.get("covered_share") or 0
    return [
        {"key": "first_run_closed", "reached": closed >= 1, "value": closed, "target": 1},
        {"key": "all_runs_closed", "reached": bool(runs) and closed == len(runs), "value": closed,
         "target": len(runs)},
        {"key": "ten_settled", "reached": len(settled) >= 10, "value": len(settled), "target": 10},
        {"key": "first_case_from_evidence", "reached": from_evidence >= 1, "value": from_evidence, "target": 1},
        {"key": "coverage_half", "reached": cov >= 50, "value": cov, "target": 50},
        {"key": "coverage_most", "reached": cov >= 80, "value": cov, "target": 80},
        {"key": "calibration", "reached": calib is not None and calib >= 80, "value": calib, "target": 80,
         "measured": total},
    ]
