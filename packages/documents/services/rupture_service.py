"""
rupture_service — ruptures, exposures and recoveries (V75-3, SPEC-rupture-tensions-and-levers §4–§6).

A DC (an anchor, or a native DC — V75-2) is a sub-system of four components; its effective level is the lowest of
the four current levels. When a validated signal justifies a change of a component's current level:

- a DROP is recorded as a rupture (tension kind "rupture") only when it has an effect: the effective level goes
  down, or the component falls from "met" against its commitment level. Its impact is then evaluated per
  realization: one "rupture_exposure" row (child of the rupture) per realization that relies on the DC, is in
  progress or planned to end after the change, and whose required level is no longer reached;
- a RISE is recorded as a recovery (kind "recovery", status "recorded" — risk management, not a risk). It resolves
  the active ruptures it compensates and their exposures ("recovered"), and lists as "enablement" rows the
  realizations it makes able to rely on the DC again or for the first time.

Nothing is re-planned and no level is changed here (P1, P4): this only records what the analyst's level change
means for the realizations. A rupture may carry an expected recovery date; once passed without recovery, an
expired-promise tension is raised (``check_overdue_recoveries``).
"""
from __future__ import annotations

from datetime import date
from typing import Optional

from sqlalchemy.orm import Session

PPSD = ("people", "process", "system", "data")
RANK = {"absent": 0, "basic": 1, "on_par": 2, "leading": 3}
ACTIVE_RE = ("proposed", "approved", "in_delivery", "on_hold")


# ── levels ───────────────────────────────────────────────────────────────────────────────────────────────

def effective_level(levels: dict) -> Optional[str]:
    """The lowest of the component levels that are set (a sub-system works at the level of its weakest part)."""
    known = [lv for lv in levels.values() if lv in RANK]
    return min(known, key=RANK.get) if known else None


def _component_rows(db: Session, project_id: int, dc_anchor_id, native_id) -> dict:
    from core.models import DCStateIndicator
    q = db.query(DCStateIndicator).filter(DCStateIndicator.project_id == project_id,
                                          DCStateIndicator.dimension == "ppsd")
    q = q.filter(DCStateIndicator.native_id == native_id) if native_id else \
        q.filter(DCStateIndicator.dc_anchor_id == dc_anchor_id, DCStateIndicator.native_id.is_(None))
    return {r.ppsd_sub: r for r in q.all() if r.ppsd_sub in PPSD}


def _lower(a, b) -> bool:
    return a in RANK and b in RANK and RANK[a] < RANK[b]


# ── the realizations at stake ────────────────────────────────────────────────────────────────────────────

def _links(db: Session, project_id: int, dc_anchor_id, native_id) -> list:
    from core.models import DCRELink
    q = db.query(DCRELink).filter(DCRELink.project_id == project_id, DCRELink.reliance.isnot(None))
    q = q.filter(DCRELink.native_id == native_id) if native_id else q.filter(DCRELink.dc_node_id == dc_anchor_id)
    return q.all()


def _still_running(db: Session, project_id: int, re_node_id: int, on: str) -> bool:
    """In progress or planned to end after the change (a realization without plan counts as planned)."""
    from core.models import REPlan
    p = db.query(REPlan).filter(REPlan.project_id == project_id, REPlan.re_node_id == re_node_id).first()
    if p is None:
        return True
    if p.lifecycle not in ACTIVE_RE:
        return False
    return p.forecast_end is None or p.forecast_end.isoformat() >= on


def _severity(link) -> str:
    if link.reliance == "required":
        return "critical" if link.criticality == "critical_path" else "high"
    return "medium"


# ── recording ────────────────────────────────────────────────────────────────────────────────────────────

def _occurred_on(db: Session, signal_ids) -> str:
    from core.models import Signal
    sig = db.get(Signal, signal_ids[0]) if signal_ids else None
    for v in (getattr(sig, "valid_from", None), getattr(sig, "stated_on", None)):
        if v:
            return str(v)[:10]
    return date.today().isoformat()


def _anchor_of(db: Session, dc_anchor_id, native_id) -> Optional[str]:
    """The anchor a tension is shown under: the anchor itself, or the native's first anchor (R3: one exists)."""
    if dc_anchor_id:
        return dc_anchor_id
    from core.models import DCMapping
    m = (db.query(DCMapping).filter(DCMapping.native_id == native_id, DCMapping.status != "rejected")
         .order_by(DCMapping.id).first())
    return m.dom_dc_id if m else None


def _label(db: Session, dc_anchor_id, native_id) -> str:
    from core.models import DCNative, DOMNode
    if native_id:
        n = db.get(DCNative, native_id)
        return n.name if n else f"native #{native_id}"
    d = db.get(DOMNode, dc_anchor_id)
    return (d.label_en if d else None) or dc_anchor_id


def on_level_change(db: Session, *, project_id: int, dc_anchor_id: Optional[str], native_id: Optional[int],
                    ppsd_sub: str, previous: Optional[str], new: Optional[str], signal_ids: Optional[list]):
    """Record the rupture or recovery a justified change of a current level means. Returns the tension or None."""
    if not signal_ids or ppsd_sub not in PPSD or previous not in RANK or new not in RANK or previous == new:
        return None
    anchor = _anchor_of(db, dc_anchor_id, native_id)
    if anchor is None:
        return None
    rows = _component_rows(db, project_id, dc_anchor_id, native_id)
    after = {d: r.current_level for d, r in rows.items()}
    after[ppsd_sub] = new
    before = dict(after, **{ppsd_sub: previous})
    commitment = rows[ppsd_sub].commitment_level if ppsd_sub in rows else None
    ctx = dict(project_id=project_id, dc_anchor_id=dc_anchor_id, native_id=native_id, anchor=anchor,
               ppsd_sub=ppsd_sub, previous=previous, new=new, signal_id=signal_ids[0],
               eff_before=effective_level(before), eff_after=effective_level(after), commitment=commitment,
               on=_occurred_on(db, signal_ids))
    if _lower(new, previous):
        return _rupture(db, ctx)
    return _recovery(db, ctx)


def _rupture(db: Session, c: dict):
    from core.models import SignalTension
    lowers_effective = _lower(c["eff_after"], c["eff_before"])
    breaks_commitment = (c["commitment"] in RANK and not _lower(c["previous"], c["commitment"])
                         and _lower(c["new"], c["commitment"]))
    if not (lowers_effective or breaks_commitment):
        return None                       # recorded in the DC history only: no effect, no tension
    name = _label(db, c["dc_anchor_id"], c["native_id"])
    t = SignalTension(project_id=c["project_id"], signal_a_id=c["signal_id"], dc_anchor_id=c["anchor"],
                      native_id=c["native_id"], kind="rupture", dimension_a=c["ppsd_sub"], direction_a="degradation",
                      level_before=c["previous"], level_after=c["new"], effective_before=c["eff_before"],
                      effective_after=c["eff_after"], occurred_on=c["on"], severity="high", status="active",
                      reason=f"{c['ppsd_sub'].capitalize()} of {name}: {c['previous']} → {c['new']} "
                             f"(DC level {c['eff_before'] or '—'} → {c['eff_after'] or '—'}).")
    db.add(t)
    db.flush()
    for lk in _links(db, c["project_id"], c["dc_anchor_id"], c["native_id"]):
        need = lk.required_level or "basic"
        if not _lower(c["eff_after"], need) or _lower(c["eff_before"], need):
            continue                      # still reached, or already out of reach before this change
        if not _still_running(db, c["project_id"], lk.re_node_id, c["on"]):
            continue
        db.add(SignalTension(project_id=c["project_id"], signal_a_id=c["signal_id"], dc_anchor_id=c["anchor"],
                             native_id=c["native_id"], kind="rupture_exposure", parent_tension_id=t.id,
                             re_node_id=lk.re_node_id, dimension_a=c["ppsd_sub"], direction_a="degradation",
                             level_before=c["eff_before"], level_after=c["eff_after"], occurred_on=c["on"],
                             severity=_severity(lk), status="active",
                             reason=f"Needs {name} at {need}; it is now at {c['eff_after']}."))
    db.flush()
    return t


def _recovery(db: Session, c: dict):
    from core.models import SignalTension
    from core.timeutil import utcnow
    name = _label(db, c["dc_anchor_id"], c["native_id"])
    rec = SignalTension(project_id=c["project_id"], signal_a_id=c["signal_id"], dc_anchor_id=c["anchor"],
                        native_id=c["native_id"], kind="recovery", dimension_a=c["ppsd_sub"],
                        direction_a="reinforcement", level_before=c["previous"], level_after=c["new"],
                        effective_before=c["eff_before"], effective_after=c["eff_after"], occurred_on=c["on"],
                        severity="low", status="recorded",
                        reason=f"{c['ppsd_sub'].capitalize()} of {name}: {c['previous']} → {c['new']} "
                               f"(DC level {c['eff_before'] or '—'} → {c['eff_after'] or '—'}).")
    db.add(rec)
    db.flush()
    recovered = set()
    q = db.query(SignalTension).filter(SignalTension.project_id == c["project_id"], SignalTension.kind == "rupture",
                                       SignalTension.status == "active")
    q = q.filter(SignalTension.native_id == c["native_id"]) if c["native_id"] else \
        q.filter(SignalTension.dc_anchor_id == c["dc_anchor_id"], SignalTension.native_id.is_(None))
    note = f"Recovered on {c['on']}: {c['ppsd_sub']} {c['previous']} → {c['new']} (tension #{rec.id})."
    for r in q.all():
        back = not _lower(c["eff_after"], r.effective_before) or \
            (r.dimension_a == c["ppsd_sub"] and c["commitment"] in RANK and not _lower(c["new"], c["commitment"]))
        if not back:
            continue
        for t in [r] + db.query(SignalTension).filter(SignalTension.parent_tension_id == r.id,
                                                      SignalTension.status == "active").all():
            t.status, t.resolved_at, t.resolution_note = "resolved", utcnow(), note
            if t.re_node_id:
                recovered.add(t.re_node_id)
    for lk in _links(db, c["project_id"], c["dc_anchor_id"], c["native_id"]):
        need = lk.required_level or "basic"
        if lk.re_node_id in recovered or not _lower(c["eff_before"], need) or _lower(c["eff_after"], need):
            continue
        db.add(SignalTension(project_id=c["project_id"], signal_a_id=c["signal_id"], dc_anchor_id=c["anchor"],
                             native_id=c["native_id"], kind="enablement", parent_tension_id=rec.id,
                             re_node_id=lk.re_node_id, dimension_a=c["ppsd_sub"], direction_a="reinforcement",
                             level_before=c["eff_before"], level_after=c["eff_after"], occurred_on=c["on"],
                             severity="low", status="recorded",
                             reason=f"Can now rely on {name}: needs {need}, now at {c['eff_after']}."))
    db.flush()
    return rec


# ── expected recovery ────────────────────────────────────────────────────────────────────────────────────

def set_expected_recovery(db: Session, project_id: int, tension_id: int, on: Optional[str]) -> None:
    from core.models import SignalTension
    t = db.query(SignalTension).filter(SignalTension.id == tension_id, SignalTension.project_id == project_id,
                                       SignalTension.kind == "rupture").first()
    if t is None:
        raise ValueError("Unknown rupture.")
    on = (on or "").strip() or None
    if on:
        try:
            date.fromisoformat(on)
        except ValueError:
            raise ValueError("The expected recovery date is a date (YYYY-MM-DD).") from None
    t.expected_recovery_on = on


def check_overdue_recoveries(db: Session, project_id: int, today: Optional[date] = None) -> int:
    """An active rupture whose expected recovery date has passed raises one expired-promise tension."""
    from core.models import SignalTension
    today_s = (today or date.today()).isoformat()
    due = (db.query(SignalTension).filter(SignalTension.project_id == project_id, SignalTension.kind == "rupture",
                                          SignalTension.status == "active",
                                          SignalTension.expected_recovery_on.isnot(None),
                                          SignalTension.expected_recovery_on < today_s).all())
    n = 0
    for r in due:
        exists = db.query(SignalTension.id).filter(SignalTension.parent_tension_id == r.id,
                                                   SignalTension.kind == "expired_promise").first()
        if exists:
            continue
        db.add(SignalTension(project_id=project_id, signal_a_id=r.signal_a_id, dc_anchor_id=r.dc_anchor_id,
                             native_id=r.native_id, kind="expired_promise", parent_tension_id=r.id,
                             dimension_a=r.dimension_a, direction_a="degradation", severity="high", status="active",
                             reason=f"Recovery expected by {r.expected_recovery_on} has not happened "
                                    f"({r.dimension_a} still {r.level_after})."))
        n += 1
    if n:
        db.flush()
    return n


def ruptures_for(db: Session, project_id: int, *, dc_anchor_id: Optional[str] = None,
                 native_ids=None, re_node_id: Optional[int] = None) -> list:
    """Ruptures, exposures, recoveries and enablements of a DC (anchor and / or natives) or of a realization."""
    from core.models import SignalTension
    q = db.query(SignalTension).filter(SignalTension.project_id == project_id,
                                       SignalTension.kind.in_(("rupture", "rupture_exposure", "recovery",
                                                               "enablement")))
    if re_node_id is not None:
        q = q.filter(SignalTension.re_node_id == re_node_id)
    elif native_ids:
        q = q.filter((SignalTension.dc_anchor_id == dc_anchor_id) | SignalTension.native_id.in_(list(native_ids)))
    else:
        q = q.filter(SignalTension.dc_anchor_id == dc_anchor_id)
    return q.order_by(SignalTension.detected_at.desc(), SignalTension.id.desc()).limit(200).all()
