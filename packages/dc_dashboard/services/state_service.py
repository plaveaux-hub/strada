"""
state_service — DC State Indicator CRUD + DO Cycle management.

All mutations:
    1. Upsert DCStateIndicator (current value)
    2. Append DCStateHistory   (immutable journal, monotonic version)
    3. Log AuditLog entry

Business invariants enforced here (not in the API layer):
    - DO cycle only moves forward (no regression allowed via API)
    - plan_transmitted is a terminal state — further changes require a new cycle
    - Accountability: only one Accountable per DC per project (role = 'accountable')
"""
from core.timeutil import utcnow

from typing import TYPE_CHECKING

if TYPE_CHECKING:  # annotations only
    from core.models import SDRISnapshot

import json
import logging
from datetime import datetime
from typing import Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from core.ai_json import safe_json_field
from core.models import (
    DCStateIndicator, DCStateHistory, DCAccountability,
    DOMNode, DC_DO_CYCLE_STATES, DC_COMMITMENT_LEVELS, DC_COMMITMENT_STATUSES, DC_STATUS_SCORE,
    commitment_status_for,
    DC_BUDGET_STATES, DC_ROADMAP_STATES,
    AuditLog, Signal, CollectionRun,
)

logger = logging.getLogger("strada.dc_dashboard")

# DO Cycle — ordered states (forward-only progression)
DO_CYCLE_ORDER = {s: i for i, s in enumerate(DC_DO_CYCLE_STATES)}


# ── Public API ────────────────────────────────────────────────────────────────

def get_dc_state(
    db: Session,
    *,
    project_id: int,
    dc_anchor_id: str,
) -> dict:
    """
    Return the full current state of a DC node across all dimensions.

    Returns:
        {
            dc_anchor_id: str,
            dc_label:     str,
            ppsd:         {people, process, system, data} → commitment status, computed (met / partially_met / not_met / unknown)
            current:      {people, process, system, data} → current level (where the organisation stands today), or None
            commitment:   {people, process, system, data} → target level wanted by management, or None
            budget:       {state, allocated, consumed, projected, currency, note}
            roadmap:      {state, note}
            do_cycle:     {state, note, progress_pct}
            accountability: {accountable: [...], responsible: [...]}
            last_updated: datetime | None
        }
    """
    indicators = (
        db.query(DCStateIndicator)
        .filter(
            DCStateIndicator.project_id  == project_id,
            DCStateIndicator.dc_anchor_id == dc_anchor_id,
        )
        .all()
    )

    dc_node = db.query(DOMNode).filter(DOMNode.id == dc_anchor_id).first()
    dc_label = (dc_node.label_en if dc_node else dc_anchor_id) or dc_anchor_id

    result = {
        "dc_anchor_id":   dc_anchor_id,
        "dc_label":       dc_label,
        "ppsd":           {"people": "unknown", "process": "unknown", "system": "unknown", "data": "unknown"},
        "commitment":     {"people": None, "process": None, "system": None, "data": None},
        "current":        {"people": None, "process": None, "system": None, "data": None},
        "ppsd_notes":     {},
        "budget":         {"state": "unknown", "allocated": None, "consumed": None, "projected": None, "currency": "EUR", "note": None},
        "roadmap":        {"state": "unknown", "note": None},
        "do_cycle":       {"state": "not_started", "note": None, "progress_pct": 0},
        "accountability": {"accountable": [], "responsible": []},
        "last_updated":   None,
    }

    for ind in indicators:
        if ind.dimension == "ppsd" and ind.ppsd_sub:
            result["ppsd"][ind.ppsd_sub] = ind.current_value
            result["commitment"][ind.ppsd_sub] = ind.commitment_level
            result["current"][ind.ppsd_sub] = ind.current_level
            result["ppsd_notes"][ind.ppsd_sub] = {"current": ind.current_note or "", "target": ind.commitment_note or ""}
        elif ind.dimension == "budget":
            result["budget"].update({
                "state":     ind.current_value,
                "allocated": ind.budget_allocated,
                "consumed":  ind.budget_consumed,
                "projected": ind.budget_projected,
                "currency":  ind.budget_currency or "EUR",
                "note":      ind.analyst_note,
            })
        elif ind.dimension == "roadmap":
            result["roadmap"].update({"state": ind.current_value, "note": ind.analyst_note})
        elif ind.dimension == "do_cycle":
            pct = _do_cycle_pct(ind.current_value)
            result["do_cycle"].update({
                "state":        ind.current_value,
                "note":         ind.analyst_note,
                "progress_pct": pct,
            })

        if result["last_updated"] is None or (ind.updated_at and ind.updated_at > result["last_updated"]):
            result["last_updated"] = ind.updated_at

    # Accountability
    accounts = (
        db.query(DCAccountability)
        .filter(
            DCAccountability.project_id  == project_id,
            DCAccountability.dc_anchor_id == dc_anchor_id,
            DCAccountability.valid_to     == None,
        )
        .all()
    )
    for a in accounts:
        party = _format_party(a)
        result["accountability"][a.role].append(party)

    return result



def get_dc_states_batch(
    db: "Session",
    *,
    project_id: int,
    dc_anchor_ids: list,
) -> dict:
    """
    Batch version of get_dc_state — retourne un dict {dc_anchor_id: state_dict}
    in 3 total queries (vs 3N with get_dc_state in a loop).

    Used by admin_workspace, my_workspace and get_project_dc_overview.
    """
    if not dc_anchor_ids:
        return {}

    # 1. All indicators in a single query
    all_indicators = (
        db.query(DCStateIndicator)
        .filter(
            DCStateIndicator.project_id   == project_id,
            DCStateIndicator.dc_anchor_id.in_(dc_anchor_ids),
        )
        .all()
    )

    # 2. All nodes in a single query
    all_nodes = (
        db.query(DOMNode)
        .filter(DOMNode.id.in_(dc_anchor_ids))
        .all()
    )
    node_map = {n.id: n for n in all_nodes}

    # 3. All accountabilities in a single query
    all_accounts = (
        db.query(DCAccountability)
        .filter(
            DCAccountability.project_id   == project_id,
            DCAccountability.dc_anchor_id.in_(dc_anchor_ids),
            DCAccountability.valid_to     == None,
        )
        .all()
    )

    # Build results in memory
    results = {}
    for dc_id in dc_anchor_ids:
        dc_node  = node_map.get(dc_id)
        results[dc_id] = _empty_state(dc_id, (dc_node.label_en if dc_node else dc_id) or dc_id)

    for ind in all_indicators:
        r = results.get(ind.dc_anchor_id)
        if r:
            _apply_indicator(r, ind)

    for acc in all_accounts:
        r = results.get(acc.dc_anchor_id)
        if r:
            r["accountability"][acc.role].append(_format_party(acc))

    return results


def _empty_state(key: str, label: str) -> dict:
    return {
        "dc_anchor_id":   key,
        "dc_label":       label,
        "ppsd":           {"people": "unknown", "process": "unknown",
                           "system": "unknown", "data": "unknown"},
        "commitment":     {"people": None, "process": None, "system": None, "data": None},
        "current":        {"people": None, "process": None, "system": None, "data": None},
        "ppsd_notes":     {},
        "budget":         {"state": "unknown", "allocated": None, "consumed": None,
                           "projected": None, "currency": "EUR", "note": None},
        "roadmap":        {"state": "unknown", "note": None},
        "do_cycle":       {"state": "not_started", "note": None, "progress_pct": 0},
        "accountability": {"accountable": [], "responsible": []},
        "last_updated":   None,
    }


def _apply_indicator(r: dict, ind) -> None:
    """Fold one state row into a state dict (get_dc_states_batch / get_unit_states_batch)."""
    if ind.dimension == "ppsd" and ind.ppsd_sub:
        r["ppsd"][ind.ppsd_sub] = ind.current_value
        r["commitment"][ind.ppsd_sub] = ind.commitment_level
        r["current"][ind.ppsd_sub] = ind.current_level
    elif ind.dimension == "budget":
        r["budget"].update({
            "state": ind.current_value, "allocated": ind.budget_allocated,
            "consumed": ind.budget_consumed, "projected": ind.budget_projected,
            "currency": ind.budget_currency or "EUR", "note": ind.analyst_note,
        })
    elif ind.dimension == "roadmap":
        r["roadmap"].update({"state": ind.current_value, "note": ind.analyst_note})
    elif ind.dimension == "do_cycle":
        r["do_cycle"].update({
            "state": ind.current_value, "note": ind.analyst_note,
            "progress_pct": _do_cycle_pct(ind.current_value),
        })
    if r["last_updated"] is None or (ind.updated_at and ind.updated_at > r["last_updated"]):
        r["last_updated"] = ind.updated_at


def get_native_states_batch(db: Session, *, project_id: int, native_units: list) -> dict:
    """V75-7b — {"n:<id>": state_dict} for native analysis units (unit_service.units, kind "native"): the
    native's own state rows; the label is the native's name with its anchor(s); the accountability is its first
    anchor's (accountability is recorded on anchors)."""
    if not native_units:
        return {}
    anchors = sorted({a for u in native_units for a in u["anchor_ids"]})
    names = {n.id: n.label_en for n in db.query(DOMNode).filter(DOMNode.id.in_(anchors)).all()} if anchors else {}
    results = {}
    for u in native_units:
        label = f"{u['label']} ({', '.join(names.get(a) or a for a in u['anchor_ids'])})"
        results[u["key"]] = _empty_state(u["key"], label)
    by_id = {u["native_id"]: results[u["key"]] for u in native_units}
    for ind in (db.query(DCStateIndicator)
                .filter(DCStateIndicator.project_id == project_id,
                        DCStateIndicator.native_id.in_(list(by_id))).all()):
        r = by_id.get(ind.native_id)
        if r:
            _apply_indicator(r, ind)
    accs: dict = {}
    if anchors:
        for acc in (db.query(DCAccountability)
                    .filter(DCAccountability.project_id == project_id, DCAccountability.dc_anchor_id.in_(anchors),
                            DCAccountability.valid_to == None).all()):  # noqa: E711
            accs.setdefault(acc.dc_anchor_id, []).append(acc)
    for u in native_units:
        for acc in accs.get(u["anchor_ids"][0], []):
            results[u["key"]]["accountability"][acc.role].append(_format_party(acc))
    return results


def get_native_trends_batch(db: Session, *, project_id: int, native_ids: list) -> dict:
    """V75-7b — {"n:<id>": {component: trend}} for native DCs, same rule as get_ppsd_trends_batch (the last two
    versions of each component of the native's own history)."""
    ids = [i for i in native_ids or [] if i is not None]
    if not ids:
        return {}
    grouped: dict = {}
    for nid, sub, val, ver in (db.query(DCStateHistory.native_id, DCStateHistory.ppsd_sub, DCStateHistory.new_value,
                                        DCStateHistory.version)
                               .filter(DCStateHistory.project_id == project_id, DCStateHistory.native_id.in_(ids),
                                       DCStateHistory.dimension == "ppsd", DCStateHistory.ppsd_sub.isnot(None))
                               .all()):
        grouped.setdefault((nid, sub), []).append((ver or 0, val))
    result = {f"n:{i}": {d: "unknown" for d in _PPSD_DIMS} for i in ids}
    for (nid, sub), versions in grouped.items():
        if sub not in _PPSD_DIMS:
            continue
        versions.sort(key=lambda v: v[0], reverse=True)
        latest = versions[0][1]
        previous = versions[1][1] if len(versions) > 1 else None
        result[f"n:{nid}"][sub] = _trend(latest, previous)
    return result


def _trend(latest, previous) -> str:
    """up / down / stable / new / unknown — from the last two values of a component."""
    latest = latest if latest in _TREND_SCORE else None
    previous = previous if previous in _TREND_SCORE else None
    if latest is None:
        return "unknown"
    if previous is None:
        return "new"
    ls, ps = _TREND_SCORE.get(latest, 0), _TREND_SCORE.get(previous, 0)
    return "up" if ls > ps else "down" if ls < ps else "stable"


def update_dc_state(
    db: Session,
    *,
    project_id: int,
    dc_anchor_id: Optional[str],
    dimension: str,
    new_value: str,
    ppsd_sub: Optional[str] = None,
    native_id: Optional[int] = None,
    analyst_note: Optional[str] = None,
    signal_ids: Optional[list] = None,
    changed_by: str = "system",
    budget_allocated: Optional[int] = None,
    budget_consumed: Optional[int] = None,
    budget_projected: Optional[int] = None,
    budget_currency: str = "EUR",
    user_id: Optional[int] = None,
    _computed: bool = False,
) -> dict:
    """
    Upsert a DCStateIndicator and append an immutable DCStateHistory entry.

    PPSD: pass a LEVEL (leading / on_par / basic / absent) — it is recorded as the current level of
    the dimension and the commitment status is recomputed. A status cannot be written directly.

    DO Cycle invariant: raises ValueError if attempting to move the cycle
    backward (e.g. from 'analysis_completed' back to 'impact_assessed').

    The row targets the anchor ``dc_anchor_id`` or, with ``native_id`` (and no anchor), a native DC
    (V75-2, m121): exactly one of the two.

    Returns: {"indicator": DCStateIndicator, "history": DCStateHistory}
    """
    _check_target(dc_anchor_id, native_id)
    if dimension == "ppsd" and not _computed:
        if new_value in DC_COMMITMENT_LEVELS:
            if not ppsd_sub:
                raise ValueError("ppsd_sub required for dimension ppsd")
            res = set_ppsd_level(
                db, project_id=project_id, dc_anchor_id=dc_anchor_id, ppsd_sub=ppsd_sub, which="current",
                level=new_value, note=analyst_note, signal_ids=signal_ids,
                changed_by=changed_by, user_id=user_id, native_id=native_id,
            )
            return {"indicator": res["indicator"], "history": res["history"] or res["status_history"]}
        raise ValueError(
            f"Invalid value '{new_value}' for dimension 'ppsd'. Give the current level "
            f"{DC_COMMITMENT_LEVELS}: the commitment status is computed from the current and target levels."
        )
    _validate_value(dimension, ppsd_sub, new_value)

    # Check DO cycle forward-only constraint
    if dimension == "do_cycle":
        existing = _get_indicator(db, project_id, dc_anchor_id, dimension, ppsd_sub, native_id)
        if existing and existing.current_value != new_value:
            old_order = DO_CYCLE_ORDER.get(existing.current_value, 0)
            new_order = DO_CYCLE_ORDER.get(new_value, 0)
            if new_order < old_order:
                raise ValueError(
                    f"DO Cycle can only move forward. "
                    f"Current: '{existing.current_value}' → requested: '{new_value}' is a regression."
                )

    # Get previous value for history
    existing = _get_indicator(db, project_id, dc_anchor_id, dimension, ppsd_sub, native_id)
    previous_value = existing.current_value if existing else None

    # Compute next version
    max_ver = (
        db.query(func.max(DCStateHistory.version))
        .filter(
            DCStateHistory.project_id   == project_id,
            _target(DCStateHistory, dc_anchor_id, native_id),
            DCStateHistory.dimension    == dimension,
            DCStateHistory.ppsd_sub     == ppsd_sub,
        )
        .scalar()
    ) or 0

    # Upsert indicator
    if existing:
        existing.current_value   = new_value
        existing.analyst_note    = analyst_note
        existing.signal_ids      = json.dumps(signal_ids) if signal_ids else existing.signal_ids
        existing.updated_by      = user_id
        existing.updated_at      = utcnow()
        if dimension == "budget":
            if budget_allocated is not None: existing.budget_allocated  = budget_allocated
            if budget_consumed  is not None: existing.budget_consumed   = budget_consumed
            if budget_projected is not None: existing.budget_projected  = budget_projected
            existing.budget_currency = budget_currency
        indicator = existing
    else:
        indicator = DCStateIndicator(
            project_id     = project_id,
            dc_anchor_id   = dc_anchor_id,
            native_id      = native_id,
            dimension      = dimension,
            ppsd_sub       = ppsd_sub,
            current_value  = new_value,
            analyst_note   = analyst_note,
            signal_ids     = json.dumps(signal_ids) if signal_ids else None,
            updated_by     = user_id,
            budget_allocated  = budget_allocated,
            budget_consumed   = budget_consumed,
            budget_projected  = budget_projected,
            budget_currency   = budget_currency,
        )
        db.add(indicator)

    # Append history
    history = DCStateHistory(
        project_id     = project_id,
        dc_anchor_id   = dc_anchor_id,
        native_id      = native_id,
        dimension      = dimension,
        ppsd_sub       = ppsd_sub,
        version        = max_ver + 1,
        previous_value = previous_value,
        new_value      = new_value,
        change_reason  = analyst_note,
        changed_by     = changed_by,
        changed_at     = utcnow(),
        effective_on   = _effective_on(db, signal_ids),
        signal_ids     = json.dumps(signal_ids) if signal_ids else None,
        budget_allocated  = budget_allocated,
        budget_consumed   = budget_consumed,
        budget_projected  = budget_projected,
    )
    db.add(history)

    # Audit log
    _audit(db, user_id, project_id, _target_ref(dc_anchor_id, native_id), dimension, ppsd_sub,
           previous_value, new_value)

    db.flush()
    return {"indicator": indicator, "history": history}


def _effective_on(db: Session, signal_ids: Optional[list]) -> Optional[str]:
    """The day a change backed by signals is true of the organisation: the latest day the signals
    speak of (their validity). None without dated signals — the change is then effective when
    recorded (changed_at)."""
    if not signal_ids:
        return None
    from core.models import Signal
    from core.temporal import signal_day
    ids = [i for i in signal_ids if isinstance(i, int)]
    days = [d for d in (signal_day(s) for s in db.query(Signal).filter(Signal.id.in_(ids)).all()) if d] if ids else []
    return max(days).isoformat() if days else None


def history_day(h):
    """When a DC history entry is true of the organisation: effective_on, else changed_at."""
    from core.temporal import period_bounds
    p = period_bounds(getattr(h, "effective_on", None))
    if p:
        return datetime(p[0].year, p[0].month, p[0].day)
    return h.changed_at


def set_ppsd_level(
    db: Session,
    *,
    project_id: int,
    dc_anchor_id: Optional[str],
    ppsd_sub: str,
    which: str,
    level: Optional[str],
    note: Optional[str] = None,
    signal_ids: Optional[list] = None,
    changed_by: str = "system",
    user_id: Optional[int] = None,
    native_id: Optional[int] = None,
) -> dict:
    """
    Set one of the two levels of a PPSD dimension of a DC, with its justification:

      which="current"  where the organisation stands today (analyst assessment; this is what an
                       arbitrated signal moves)
      which="target"   the level of commitment wanted by management (never moved by a signal)

    ``level`` is leading / on_par / basic / absent, or None to clear it. The change is journaled
    (dimension "current_level" or "commitment"), then the commitment status is recomputed from the
    gap between the two levels and journaled under "ppsd" when it changes.

    The DC is the anchor ``dc_anchor_id`` or, with ``native_id`` (and no anchor), a native DC (m121).

    Returns {"indicator", "history" (the level change, or None when nothing changed),
             "status_history" (the status change, or None)}.
    """
    _check_target(dc_anchor_id, native_id)
    if ppsd_sub not in ("people", "process", "system", "data"):
        raise ValueError(f"ppsd_sub must be people, process, system or data, got: {ppsd_sub!r}")
    if which not in ("current", "target"):
        raise ValueError(f"which must be 'current' or 'target', got: {which!r}")
    if level is not None and level not in DC_COMMITMENT_LEVELS:
        raise ValueError(f"Invalid level '{level}'. Valid: {DC_COMMITMENT_LEVELS}")

    level_attr, note_attr, journal_dim = (
        ("current_level", "current_note", "current_level") if which == "current"
        else ("commitment_level", "commitment_note", "commitment")
    )
    indicator = _get_indicator(db, project_id, dc_anchor_id, "ppsd", ppsd_sub, native_id)
    if indicator is None:
        indicator = DCStateIndicator(project_id=project_id, dc_anchor_id=dc_anchor_id, native_id=native_id,
                                     dimension="ppsd", ppsd_sub=ppsd_sub, current_value="unknown",
                                     updated_by=user_id)
        db.add(indicator)
    previous = getattr(indicator, level_attr)
    note_changed = note is not None and (note or None) != getattr(indicator, note_attr)
    if note is not None:
        setattr(indicator, note_attr, note or None)
    if signal_ids:
        indicator.signal_ids = json.dumps(signal_ids)

    history = None
    if previous != level:
        setattr(indicator, level_attr, level)
        max_ver = (
            db.query(func.max(DCStateHistory.version))
            .filter(DCStateHistory.project_id == project_id, _target(DCStateHistory, dc_anchor_id, native_id),
                    DCStateHistory.dimension == journal_dim, DCStateHistory.ppsd_sub == ppsd_sub)
            .scalar()
        ) or 0
        history = DCStateHistory(
            project_id=project_id, dc_anchor_id=dc_anchor_id, native_id=native_id, dimension=journal_dim,
            ppsd_sub=ppsd_sub, version=max_ver + 1, previous_value=previous, new_value=level or "not_set",
            change_reason=note or None, signal_ids=json.dumps(signal_ids) if signal_ids else None,
            changed_by=changed_by, changed_at=utcnow(), effective_on=_effective_on(db, signal_ids),
        )
        db.add(history)
        _audit(db, user_id, project_id, _target_ref(dc_anchor_id, native_id), journal_dim, ppsd_sub, previous,
               level or "not_set")
        _after_level_change(db, project_id, dc_anchor_id, native_id, which, ppsd_sub, previous, level, signal_ids)
    if previous != level or note_changed:
        indicator.updated_by = user_id
        indicator.updated_at = utcnow()
    db.flush()

    status_history = None
    status = commitment_status_for(indicator.current_level, indicator.commitment_level)
    if status != indicator.current_value:
        status_history = update_dc_state(
            db, project_id=project_id, dc_anchor_id=dc_anchor_id, dimension="ppsd", ppsd_sub=ppsd_sub,
            new_value=status, signal_ids=signal_ids, changed_by=changed_by, user_id=user_id, native_id=native_id,
            analyst_note=(f"Current level '{indicator.current_level or 'not set'}' against target level "
                          f"'{indicator.commitment_level or 'not set'}'."),
            _computed=True,
        )["history"]
    return {"indicator": indicator, "history": history, "status_history": status_history}


def get_native_levels(db: Session, native_ids) -> dict:
    """{native_id: {component: levels}} — the PPSD levels of native DCs, read from their state rows (m121).
    ``levels`` carries current_level / current_note / target_level / target_note (target = commitment level),
    the shape the What-If and readiness pages read."""
    from types import SimpleNamespace
    ids = [i for i in (native_ids or []) if i is not None]
    out: dict = {}
    if not ids:
        return out
    rows = (db.query(DCStateIndicator)
            .filter(DCStateIndicator.native_id.in_(ids), DCStateIndicator.dimension == "ppsd").all())
    for r in rows:
        out.setdefault(r.native_id, {})[r.ppsd_sub] = SimpleNamespace(
            current_level=r.current_level, current_note=r.current_note,
            target_level=r.commitment_level, target_note=r.commitment_note)
    return out


def set_commitment_level(db: Session, *, project_id: int, dc_anchor_id: Optional[str], ppsd_sub: str,
                         level: Optional[str], analyst_note: Optional[str] = None,
                         changed_by: str = "system", user_id: Optional[int] = None,
                         native_id: Optional[int] = None) -> dict:
    """Set the target: the level of commitment wanted by management (see set_ppsd_level)."""
    return set_ppsd_level(db, project_id=project_id, dc_anchor_id=dc_anchor_id, ppsd_sub=ppsd_sub,
                          which="target", level=level, note=analyst_note,
                          changed_by=changed_by, user_id=user_id, native_id=native_id)


def get_dc_history(
    db: Session,
    *,
    project_id: int,
    dc_anchor_id: str,
    dimension: Optional[str] = None,
    limit: int = 50,
) -> list:
    """
    Return DCStateHistory entries for a DC node, newest first.
    Optionally filtered by dimension.
    """
    q = (
        db.query(DCStateHistory)
        .filter(
            DCStateHistory.project_id   == project_id,
            DCStateHistory.dc_anchor_id == dc_anchor_id,
        )
        .order_by(DCStateHistory.changed_at.desc())
    )
    if dimension:
        q = q.filter(DCStateHistory.dimension == dimension)
    return q.limit(limit).all()


def get_project_dc_overview(
    db: Session,
    *,
    project_id: int,
) -> list:
    """
    Return a summary of DC state across all active DC nodes in the project.
    Used for the project-level DC dashboard overview table.

    Returns list of:
        {dc_anchor_id, dc_label, do_cycle_state, do_cycle_pct,
         ppsd_summary, budget_state, roadmap_state, accountability_ok}
    """
    from core.models import DOMActivation

    activations = (
        db.query(DOMActivation)
        .filter(
            DOMActivation.project_id == project_id,
            DOMActivation.active     == True,
        )
        .all()
    )

    # Batch — 3 total queries instead of 3N
    dc_ids  = [act.dom_node_id for act in activations]
    states  = get_dc_states_batch(db, project_id=project_id, dc_anchor_ids=dc_ids)
    act_map = {act.dom_node_id: act for act in activations}

    overview = []
    for dc_id, state in states.items():
        act  = act_map.get(dc_id)
        ppsd = state["ppsd"]
        ppsd_levels = [ppsd[d] for d in ("people", "process", "system", "data")]
        overview.append({
            "dc_anchor_id":      dc_id,
            "dc_label":          state["dc_label"],
            "do_cycle_state":    state["do_cycle"]["state"],
            "do_cycle_pct":      state["do_cycle"]["progress_pct"],
            "ppsd":              ppsd,
            "commitment":        state["commitment"],
            "current":           state["current"],
            "ppsd_worst":        _worst_ppsd(ppsd_levels),
            "budget_state":      state["budget"]["state"],
            "roadmap_state":     state["roadmap"]["state"],
            "accountability_ok": bool(state["accountability"]["accountable"]),
            "last_updated":      state["last_updated"],
            "assigned_to":       act.assigned_to if act else None,
            "assignee_name":     (act.assignee.display_name
                                  if act and act.assigned_to and act.assignee else None),
            "updated_by":        act.updated_by if act else None,
        })

    overview.sort(key=lambda x: (
        -DO_CYCLE_ORDER.get(x["do_cycle_state"], 0),
        x["dc_label"]
    ))
    return overview


# ── v0.40 — PPSD Trends & Trajectory ─────────────────────────────────────────

# Numeric score of a commitment status, for trend direction and charts.
# Journal rows written before m094 hold level words: they are not in this map and are ignored,
# so trends restart at the migration.
_TREND_SCORE = {"met": 3, "partially_met": 2, "not_met": 1, "unknown": 0}
_PPSD_DIMS   = ("people", "process", "system", "data")


def get_ppsd_trends_batch(
    db: Session,
    *,
    project_id: int,
    dc_anchor_ids: list,
) -> dict:
    """
    Compute PPSD trend direction for N DCs in 2 SQL queries.

    For each DC × ppsd_sub, compare the last two DCStateHistory versions:
      - new_score > prev_score → 'up'
      - new_score < prev_score → 'down'
      - new_score == prev_score → 'stable'
      - only one version exists → 'new'
      - no history → 'unknown'

    Returns:
      {
        dc_anchor_id: {
          'people':  'up'|'down'|'stable'|'new'|'unknown',
          'process': ...,
          'system':  ...,
          'data':    ...,
        },
        ...
      }

    Performance: 2 queries for N DCs (not N×4 queries).
    """
    if not dc_anchor_ids:
        return {}

    # Query last 2 versions per (dc_anchor_id, ppsd_sub) — one pass
    from sqlalchemy import text as _text

    # SQLite supports ROW_NUMBER() since 3.25 (2018).
    # SQLite does not support IN :param with a tuple — build explicit placeholders.
    placeholders = ", ".join(f":dc_{i}" for i in range(len(dc_anchor_ids)))
    params = {"project_id": project_id}
    for i, dc_id in enumerate(dc_anchor_ids):
        params[f"dc_{i}"] = dc_id

    # Security: validate dc_anchor_ids before interpolating into SQL placeholder names.
    # Values are bound via params dict — this prevents SQLi even without validation.
    # Validation adds defence-in-depth for the placeholder name construction.
    import re as _re
    for _dc_id in dc_anchor_ids:
        if not _re.match(r'^[A-Za-z0-9_.\\-]+$', str(_dc_id)):
            raise ValueError(f"Invalid dc_anchor_id format: {_dc_id!r}")

    raw = db.execute(_text(f"""
        SELECT dc_anchor_id, ppsd_sub, new_value, version,
               ROW_NUMBER() OVER (
                   PARTITION BY dc_anchor_id, ppsd_sub
                   ORDER BY version DESC
               ) AS rn
        FROM dc_state_history
        WHERE project_id   = :project_id
          AND dc_anchor_id IN ({placeholders})
          AND dimension    = 'ppsd'
          AND ppsd_sub IS NOT NULL
    """), params).fetchall()

    # Group: { (dc_anchor_id, ppsd_sub): [(new_value, rn), ...] }
    grouped: dict = {}
    for row in raw:
        key = (row[0], row[1])
        if key not in grouped:
            grouped[key] = []
        grouped[key].append((row[2], int(row[4])))  # (new_value, rn)

    # Build result
    result: dict = {dc: {d: "unknown" for d in _PPSD_DIMS} for dc in dc_anchor_ids}
    for (dc_id, ppsd_sub), versions in grouped.items():
        if dc_id not in result:
            continue
        # rn=1 is most recent, rn=2 is previous
        latest   = next((v for v, rn in versions if rn == 1), None)
        previous = next((v for v, rn in versions if rn == 2), None)
        if latest not in _TREND_SCORE:
            latest = None
        if previous not in _TREND_SCORE:
            previous = None

        if latest is None:
            trend = "unknown"
        elif previous is None:
            trend = "new"
        else:
            ls = _TREND_SCORE.get(latest,   0)
            ps = _TREND_SCORE.get(previous, 0)
            if ls > ps:
                trend = "up"
            elif ls < ps:
                trend = "down"
            else:
                trend = "stable"

        if ppsd_sub in _PPSD_DIMS:
            result[dc_id][ppsd_sub] = trend

    return result


def build_trajectory_chart_data(
    db: Session,
    *,
    project_id: int,
    dc_anchor_id: str,
) -> dict:
    """
    Build Chart.js-ready data for the PPSD trajectory chart in DC Detail.

    Returns:
    {
      "by_date": {
        # Chronological axis — each point = one DCStateHistory mutation
        "labels": ["2024-01-15", "2024-03-20", ...],
        "datasets": [
          {"label": "People",  "data": [2, 2, 3, ...], "strong_flags": [false, true, ...]},
          {"label": "Process", "data": [1, 2, 2, ...], "strong_flags": [...]},
          {"label": "System",  "data": [3, 3, 2, ...], "strong_flags": [...]},
          {"label": "Data",    "data": [2, 2, 2, ...], "strong_flags": [...]},
        ]
      },
      "by_run": {
        # CollectionRun axis — one point per (run, ppsd_sub) = most recent value at run close
        "labels": ["Baseline 2024", "Q1 2025", ...],
        "datasets": [...same structure...]
      },
      "collection_runs": [
        {"id": 1, "label": "Baseline 2024", "is_baseline": true,
         "start_date": "2024-01-01", "end_date": "2024-06-30"}
      ]
    }
    """

    MAT = _TREND_SCORE  # not_met=1, partially_met=2, met=3

    # ── 1. Fetch all PPSD history for this DC, oldest first ───────────────
    history_rows = (
        db.query(DCStateHistory)
        .filter(
            DCStateHistory.project_id   == project_id,
            DCStateHistory.dc_anchor_id == dc_anchor_id,
            DCStateHistory.dimension    == "ppsd",
            DCStateHistory.ppsd_sub.isnot(None),
        )
        .order_by(DCStateHistory.changed_at.asc())
        .all()
    )

    # ── 2. Fetch signal assertion_type for strong-flag markers ────────────
    # Collect all signal_ids referenced in history
    all_sig_ids: set = set()
    for h in history_rows:
        if h.signal_ids:
            ids = safe_json_field(h.signal_ids, default=[], expect_type=list)
            for sid in ids:
                if isinstance(sid, int):
                    all_sig_ids.add(sid)

    strong_sig_ids: set = set()
    if all_sig_ids:
        sigs = db.query(Signal.id, Signal.assertion_type, Signal.signal_class).filter(
            Signal.id.in_(list(all_sig_ids))
        ).all()
        for sid, atype, sclass in sigs:
            if atype == "declarative" and sclass in ("decision", "contextual", "operational"):
                strong_sig_ids.add(sid)

    def _is_strong_history(h: DCStateHistory) -> bool:
        if not h.signal_ids:
            return False
        ids = safe_json_field(h.signal_ids, default=[], expect_type=list)
        return any(sid in strong_sig_ids for sid in ids)

    # ── 3. Build by_date dataset ──────────────────────────────────────────
    dim_points: dict = {d: [] for d in _PPSD_DIMS}  # {dim: [(date_str, score, is_strong)]}
    for h in history_rows:
        dim = h.ppsd_sub
        if dim not in _PPSD_DIMS or h.new_value not in MAT:
            continue
        date_str = h.changed_at.strftime("%Y-%m-%d") if h.changed_at else "?"
        score    = MAT.get(h.new_value, 0)
        is_str   = _is_strong_history(h)
        dim_points[dim].append((date_str, score, is_str))

    # Merge all unique dates across dimensions into one sorted timeline
    all_dates_set = set()
    for pts in dim_points.values():
        for date_str, _, _ in pts:
            all_dates_set.add(date_str)
    all_dates = sorted(all_dates_set)

    def _fill_series(dim: str, timeline: list) -> tuple[list, list]:
        """Forward-fill values for a dimension across the shared timeline."""
        pts = {d: (s, f) for d, s, f in dim_points[dim]}
        values: list = []
        flags:  list = []
        last_score = None
        for date in timeline:
            if date in pts:
                last_score = pts[date][0]
                flags.append(pts[date][1])
            else:
                flags.append(False)
            values.append(last_score)  # None = no data yet (Chart.js skips nulls)
        return values, flags

    dim_colors = {
        "people":  "#a78bfa",
        "process": "#f59e42",
        "system":  "#4f8cff",
        "data":    "#34d399",
    }
    by_date_datasets = []
    for dim in _PPSD_DIMS:
        values, flags = _fill_series(dim, all_dates)
        by_date_datasets.append({
            "label":        dim.capitalize(),
            "data":         values,
            "strong_flags": flags,
            "borderColor":  dim_colors[dim],
            "backgroundColor": dim_colors[dim] + "33",
            "tension":      0.3,
            "pointRadius":  5,
        })

    # ── 4. Fetch CollectionRuns for this project ──────────────────────────
    runs = (
        db.query(CollectionRun)
        .filter(CollectionRun.project_id == project_id)
        .order_by(CollectionRun.created_at.asc())
        .all()
    )

    runs_meta = [
        {
            "id":          r.id,
            "label":       r.period_label,
            "is_baseline": r.is_baseline,
            "run_type":    r.run_type,
            "start_date":  r.period_start or (r.created_at.strftime("%Y-%m-%d") if r.created_at else None),
            "end_date":    r.period_end   or (r.closed_at.strftime("%Y-%m-%d")  if r.closed_at  else None),
        }
        for r in runs
    ]

    # ── 5. Build by_run dataset ───────────────────────────────────────────
    # For each run, find the last DCStateHistory version for each ppsd_sub
    # whose changed_at <= run.closed_at (or now if still open)
    by_run_labels = [r["label"] for r in runs_meta]
    by_run_datasets = []

    for dim in _PPSD_DIMS:
        values: list = []
        flags:  list = []
        for run_info, run_obj in zip(runs_meta, runs):
            cutoff = run_obj.closed_at or utcnow()
            # Find most recent history entry for this dim at or before cutoff
            best = next(
                (
                    (MAT.get(h.new_value, 0), _is_strong_history(h))
                    for h in reversed(history_rows)
                    if h.ppsd_sub == dim
                    and h.new_value in MAT
                    and h.changed_at
                    and h.changed_at <= cutoff
                ),
                (None, False),
            )
            values.append(best[0])
            flags.append(best[1])
        by_run_datasets.append({
            "label":        dim.capitalize(),
            "data":         values,
            "strong_flags": flags,
            "borderColor":  dim_colors[dim],
            "backgroundColor": dim_colors[dim] + "33",
            "tension":      0.3,
            "pointRadius":  6,
        })

    return {
        "by_date": {
            "labels":   all_dates,
            "datasets": by_date_datasets,
        },
        "by_run": {
            "labels":   by_run_labels,
            "datasets": by_run_datasets,
        },
        "collection_runs": runs_meta,
        "status_scale": {
            "0": "—",
            "1": "Not met",
            "2": "Partially met",
            "3": "Met",
        },
    }


def assign_accountability(
    db: Session,
    *,
    project_id: int,
    dc_anchor_id: str,
    role: str,
    party_type: str,
    user_id: Optional[int] = None,
    org_unit_id: Optional[int] = None,
    party_name: Optional[str] = None,
    governance_model: str = "centralized",
    assigned_by_user_id: Optional[int] = None,
    notes: Optional[str] = None,
) -> DCAccountability:
    """
    Assign Accountable or Responsible party to a DC node.

    Invariant: only one Accountable per DC per project.
    If role='accountable' and one already exists, the previous is closed
    (valid_to set) and a new one is created.
    """
    if role not in ("accountable", "responsible"):
        raise ValueError(f"Invalid role: {role}. Must be 'accountable' or 'responsible'.")
    if party_type not in ("user", "org_unit", "free_text"):
        raise ValueError(f"Invalid party_type: {party_type}")
    if not any([user_id, org_unit_id, party_name]):
        raise ValueError("At least one of user_id, org_unit_id, party_name must be provided.")

    # Close existing accountable if replacing
    if role == "accountable":
        existing_acc = (
            db.query(DCAccountability)
            .filter(
                DCAccountability.project_id  == project_id,
                DCAccountability.dc_anchor_id == dc_anchor_id,
                DCAccountability.role         == "accountable",
                DCAccountability.valid_to     == None,
            )
            .first()
        )
        if existing_acc:
            existing_acc.valid_to = utcnow().strftime("%Y-%m")

    acc = DCAccountability(
        project_id      = project_id,
        dc_anchor_id    = dc_anchor_id,
        role            = role,
        governance_model= governance_model,
        party_type      = party_type,
        user_id         = user_id,
        org_unit_id     = org_unit_id,
        party_name      = party_name,
        assigned_by     = assigned_by_user_id,
        notes           = notes,
    )
    db.add(acc)
    db.flush()
    return acc


# ── Private helpers ───────────────────────────────────────────────────────────

def _after_level_change(db, project_id, dc_anchor_id, native_id, which, ppsd_sub, previous, level,
                        signal_ids) -> None:
    """A justified change of a current level may be a rupture or a recovery (V75-3): recorded, never blocking."""
    if which != "current" or not signal_ids:
        return
    from packages.documents.services.rupture_service import on_level_change
    db.flush()
    try:
        with db.begin_nested():
            on_level_change(db, project_id=project_id, dc_anchor_id=dc_anchor_id, native_id=native_id,
                            ppsd_sub=ppsd_sub, previous=previous, new=level, signal_ids=signal_ids)
    except Exception as exc:              # a rupture that cannot be recorded never stops the level change
        logger.warning("rupture not recorded for %s / %s: %s", _target_ref(dc_anchor_id, native_id), ppsd_sub, exc)


def _check_target(dc_anchor_id, native_id) -> None:
    """A state row targets an anchor or a native DC — exactly one of the two (m121)."""
    if (dc_anchor_id is None) == (native_id is None):
        raise ValueError("A DC state targets either a DC anchor or a native DC, not both and not neither.")


def _target(model, dc_anchor_id, native_id):
    """Filter on the anchor, or on the native when one is given."""
    return model.native_id == native_id if native_id is not None else model.dc_anchor_id == dc_anchor_id


def _target_ref(dc_anchor_id, native_id) -> str:
    """How the DC is written in the audit log: the anchor id, or n:<native id> (as in dc_prerequisites)."""
    return dc_anchor_id if native_id is None else f"n:{native_id}"


def _get_indicator(
    db: Session,
    project_id: int,
    dc_anchor_id: Optional[str],
    dimension: str,
    ppsd_sub: Optional[str],
    native_id: Optional[int] = None,
) -> Optional[DCStateIndicator]:
    return (
        db.query(DCStateIndicator)
        .filter(
            DCStateIndicator.project_id  == project_id,
            _target(DCStateIndicator, dc_anchor_id, native_id),
            DCStateIndicator.dimension    == dimension,
            DCStateIndicator.ppsd_sub     == ppsd_sub,
        )
        .first()
    )


def _validate_value(dimension: str, ppsd_sub: Optional[str], value: str):
    valid_map = {
        "ppsd":     DC_COMMITMENT_STATUSES,
        "budget":   DC_BUDGET_STATES,
        "roadmap":  DC_ROADMAP_STATES,
        "do_cycle": DC_DO_CYCLE_STATES,
    }
    if dimension not in valid_map:
        raise ValueError(f"Invalid dimension: '{dimension}'. Must be one of {list(valid_map)}")
    if dimension == "ppsd" and ppsd_sub not in ("people", "process", "system", "data"):
        raise ValueError(f"ppsd_sub required for dimension 'ppsd', got: {ppsd_sub!r}")
    if value not in valid_map[dimension]:
        raise ValueError(
            f"Invalid value '{value}' for dimension '{dimension}'. "
            f"Valid: {valid_map[dimension]}"
        )


def _do_cycle_pct(state: str) -> int:
    """Convert DO cycle state to % progress (0–100)."""
    order = DO_CYCLE_ORDER.get(state, 0)
    max_order = len(DC_DO_CYCLE_STATES) - 1
    return round(order / max_order * 100) if max_order else 0


def _worst_ppsd(statuses: list) -> str:
    """Return the worst commitment status across the 4 dimensions (not_met < partially_met < met).
    "unknown" only wins when nothing has been assessed."""
    assessed = [s for s in statuses if s in DC_STATUS_SCORE]
    return min(assessed, key=lambda x: DC_STATUS_SCORE[x], default="unknown")


def _format_party(acc: DCAccountability) -> dict:
    if acc.party_type == "user" and acc.user:
        return {"type": "user", "id": acc.user_id, "name": acc.user.display_name}
    elif acc.party_type == "org_unit" and acc.org_unit:
        return {"type": "org_unit", "id": acc.org_unit_id, "name": acc.org_unit.name}
    else:
        return {"type": "free_text", "name": acc.party_name or "?"}


def _audit(db, user_id, project_id, dc_anchor_id, dimension, ppsd_sub,
           previous_value, new_value):
    sub = f"/{ppsd_sub}" if ppsd_sub else ""
    db.add(AuditLog(
        user_id     = user_id or 1,
        action      = "updated",
        entity_type = "dc_state",
        entity_id   = dc_anchor_id,
        project_id  = project_id,
        description = (
            f"DC state updated: {dc_anchor_id} [{dimension}{sub}] "
            f"{previous_value or 'new'} → {new_value}"
        ),
    ))


# ── SDRI Snapshot persistence ─────────────────────────────────────────────────

# Commitment status score for the SDRI gap; a commitment that is not assessed counts as not met.
_STATUS_GAP_SCORE = {**DC_STATUS_SCORE, "unknown": 0.0}
_BUDGET_RISK = {"unfunded": 1.0, "unknown": 0.8, "partial": 0.5, "funded": 0.0}
_ROADMAP_RISK = {"delayed": 1.0, "on_hold": 0.8, "unknown": 0.6,
                 "planned": 0.3, "in_progress": 0.2, "completed": 0.0}


# ANA-10: validated signals weight the gap — risk/lost_value amplify it, value_capture/opportunity attenuate it
_MOTIVATION_WEIGHT = {"risk": 1.35, "lost_value": 1.20, "constraint": 1.10,
                      "opportunity": 0.90, "value_capture": 0.85}


def _geo_mean(weights: list) -> float:
    """Geometric mean of motivation weights (1.0 when none) — prevents outliers from dominating."""
    import math
    if not weights:
        return 1.0
    return math.exp(sum(math.log(w) for w in weights) / len(weights))


def _sdri_discounts(db: Session, project_id: int, dc_ids: list) -> tuple:
    """(anchors with a validated SKOS mapping, {anchor: discount}) — the best validated discount, else the best
    discount at all, else 0.5 (no mapping). Discount amplification: gap *= (2 - discount)."""
    from core.models import SKOSInterMapping

    def best(validated_only: bool) -> dict:
        q = (db.query(SKOSInterMapping.source_id, func.max(SKOSInterMapping.discount_factor).label("best"))
             .filter(SKOSInterMapping.project_id == project_id, SKOSInterMapping.source_id.in_(dc_ids),
                     SKOSInterMapping.status == "active"))
        if validated_only:
            q = q.filter(SKOSInterMapping.validated == True)  # noqa: E712
        return {r.source_id: r.best for r in q.group_by(SKOSInterMapping.source_id).all()}

    validated, any_ = best(True), best(False)
    out = {}
    for dc in dc_ids:
        v = validated.get(dc, any_.get(dc))
        out[dc] = float(v if v is not None else 0.5)
    return set(validated), out


def _sdri_motivations(db: Session, project_id: int, nba: dict) -> dict:
    """{unit key: [motivation weight]} of the validated, current signals (V75-7 unit rule)."""
    from core.models import Signal
    from packages.dc_dashboard.services import unit_service as us
    sigs = (db.query(Signal).filter(Signal.project_id == project_id,
                                    Signal.status.in_(["validated", "reformulated"]),
                                    Signal.temporal_status != "superseded", Signal.motivation.isnot(None)).all())
    out: dict = {}
    for key, lst in us.signals_by_unit(db, project_id, sigs, nba).items():
        out[key] = [_MOTIVATION_WEIGHT.get(s.motivation, 1.0) for s in lst]
    return out


def compute_sdri(db: Session, *, project_id: int) -> dict:
    """
    Compute current SDRI scores without persisting.

    Returns {sdri_score, ppsd_score, budget_score, roadmap_score,
             dc_count, signal_count, tension_count, mapping_consistency_rate}.

    v0.32 performance: replaces 5×N per-DC queries with 3 bulk queries:
      1. All DOMActivation for the project
      2. All DCStateIndicator for the project (ppsd + budget + roadmap)
      3. Best SKOSInterMapping discount per DC (GROUP BY source_id)

    Discount amplification: gap *= (2 - best_discount).
      discount=1.0 (validated) → no amplification.
      discount=0.5 (no mapping) → gap amplified by 1.5×.
    """
    from core.models import DOMActivation, Signal, SignalTension

    # ── 1. Active DC anchors ──────────────────────────────────────────────────
    activations = (
        db.query(DOMActivation.dom_node_id)
        .filter(DOMActivation.project_id == project_id, DOMActivation.active == True)
        .all()
    )
    dc_ids = [a.dom_node_id for a in activations]
    dc_count = len(dc_ids)

    if dc_count == 0:
        return {"sdri_score": 0.0, "ppsd_score": 0.0,
                "budget_score": 0.0, "roadmap_score": 0.0,
                "dc_count": 0, "signal_count": 0, "tension_count": 0,
                "mapping_consistency_rate": 0.0}

    # ── 2. Analysis units (V75-7): an anchor with natives is replaced by its natives, each its own unit ──
    from packages.dc_dashboard.services import unit_service as us
    nba = us.natives_by_anchor(db, project_id, dc_ids)
    unit_list = us.units(db, project_id, dc_ids, nba)
    dc_count = len(unit_list)
    rows_of = us.unit_indicators(db, project_id, unit_list, ["ppsd", "budget", "roadmap"])
    mapped_anchors, discount_of = _sdri_discounts(db, project_id, dc_ids)
    mot_by_unit = _sdri_motivations(db, project_id, nba)

    ppsd_gaps, budget_risks, roadmap_risks = [], [], []
    mapped_units = 0
    for u in unit_list:
        # discount of the unit: the best of its anchors' (a native keeps its anchor's place in the chain)
        best_discount = max(discount_of.get(a, 0.5) for a in u["anchor_ids"])
        if any(a in mapped_anchors for a in u["anchor_ids"]):
            mapped_units += 1
        rows = rows_of.get(u["key"], [])
        ppsd_vals = [r.current_value for r in rows if r.dimension == "ppsd"]
        # PPSD commitment gap: share of the commitments that are not met
        raw_gap = (1 - sum(_STATUS_GAP_SCORE.get(v, 0.0) for v in ppsd_vals) / len(ppsd_vals)) if ppsd_vals else 1.0
        ppsd_gaps.append(min(1.0, raw_gap * (2.0 - best_discount) * _geo_mean(mot_by_unit.get(u["key"], []))))
        budget = next((r.current_value for r in rows if r.dimension == "budget"), "unknown")
        roadmap = next((r.current_value for r in rows if r.dimension == "roadmap"), "unknown")
        budget_risks.append(_BUDGET_RISK.get(budget, 0.8))
        roadmap_risks.append(_ROADMAP_RISK.get(roadmap, 0.6))
    mapped_dc_count = mapped_units

    ppsd_score    = round(sum(ppsd_gaps)    / dc_count * 100, 1)
    budget_score  = round(sum(budget_risks)  / dc_count * 100, 1)
    roadmap_score = round(sum(roadmap_risks) / dc_count * 100, 1)
    sdri_score    = round(ppsd_score * 0.5 + budget_score * 0.3 + roadmap_score * 0.2, 1)

    mapping_consistency_rate = round(mapped_dc_count / dc_count * 100, 1)

    signal_count = (
        db.query(Signal)
        .filter(
            Signal.project_id == project_id,
            Signal.status.in_(["validated", "reformulated"]),
            Signal.temporal_status != "superseded",
        )
        .count()
    )
    tension_count = (
        db.query(SignalTension)
        .filter(SignalTension.project_id == project_id,
                SignalTension.status == "active")
        .count()
    )

    return {
        "sdri_score":               sdri_score,
        "ppsd_score":               ppsd_score,
        "budget_score":             budget_score,
        "roadmap_score":            roadmap_score,
        "dc_count":                 dc_count,
        "signal_count":             signal_count,
        "tension_count":            tension_count,
        "mapping_consistency_rate": mapping_consistency_rate,
    }

def take_sdri_snapshot(
    db: Session,
    *,
    project_id: int,
    notes: Optional[str] = None,
    force: bool = False,
) -> "SDRISnapshot":
    """
    Compute and persist an SDRI snapshot.

    If force=False (default), skips if a snapshot already exists today.
    Returns the snapshot (new or existing).
    """
    from core.models import SDRISnapshot
    from datetime import date

    if not force:
        today_start = datetime.combine(date.today(), datetime.min.time())
        existing = (
            db.query(SDRISnapshot)
            .filter(
                SDRISnapshot.project_id  == project_id,
                SDRISnapshot.snapshot_at >= today_start,
            )
            .first()
        )
        if existing:
            return existing

    scores = compute_sdri(db, project_id=project_id)
    snap = SDRISnapshot(
        project_id    = project_id,
        sdri_score    = scores["sdri_score"],
        ppsd_score    = scores["ppsd_score"],
        budget_score  = scores["budget_score"],
        roadmap_score = scores["roadmap_score"],
        dc_count      = scores["dc_count"],
        signal_count  = scores["signal_count"],
        tension_count = scores["tension_count"],
        mapping_consistency_rate = scores.get("mapping_consistency_rate"),  # v0.32
        notes         = notes,
    )
    db.add(snap)
    db.flush()
    return snap


def get_sdri_history(
    db: Session,
    *,
    project_id: int,
    limit: int = 90,
) -> list[dict]:
    """The latest ``limit`` SDRI snapshots, ordered oldest→newest for trend charts."""
    from core.models import SDRISnapshot
    snaps = (
        db.query(SDRISnapshot)
        .filter(SDRISnapshot.project_id == project_id)
        .order_by(SDRISnapshot.snapshot_at.desc(), SDRISnapshot.id.desc())
        .limit(limit)
        .all()
    )[::-1]
    return [
        {
            "id":            s.id,
            "snapshot_at":   s.snapshot_at.isoformat(),
            "sdri_score":    s.sdri_score,
            "ppsd_score":    s.ppsd_score,
            "budget_score":  s.budget_score,
            "roadmap_score": s.roadmap_score,
            "dc_count":      s.dc_count,
            "signal_count":  s.signal_count,
            "tension_count": s.tension_count,
            "notes":         s.notes,
        }
        for s in snaps
    ]

# ── Collaboration: responsible analyst assignment (m042) ──────────────────

def assign_dc_analyst(
    db: Session,
    *,
    project_id: int,
    dc_anchor_id: str,
    analyst_user_id: int | None,
    assigned_by_user_id: int,
) -> dict:
    """
    Assigns (or unassigns if analyst_user_id=None) a responsible analyst to a DC.
    Verifies that the assignee is a member of the project.
    Emits a ProjectNotification to the designated analyst.

    Returns:
        {"dc_anchor_id": str, "assigned_to": int|None, "assignee_name": str|None}
    """
    from core.models import DOMActivation, User, ProjectMember
    from core.auth import notify_project

    # Verify assignee is a project member (if assigning, not unassigning)
    if analyst_user_id is not None:
        is_member = db.query(ProjectMember).filter(
            ProjectMember.project_id == project_id,
            ProjectMember.user_id    == analyst_user_id,
        ).first()
        if not is_member:
            raise ValueError(
                f"User {analyst_user_id} is not a member of project {project_id}. "
                "Please add them first via project settings."
            )

    act = (
        db.query(DOMActivation)
        .filter(
            DOMActivation.project_id == project_id,
            DOMActivation.dom_node_id == dc_anchor_id,
        )
        .first()
    )
    if not act:
        raise ValueError(f"DC '{dc_anchor_id}' not found in project {project_id}")

    act.assigned_to = analyst_user_id
    act.assigned_by = assigned_by_user_id
    act.assigned_at = utcnow()
    act.updated_by  = assigned_by_user_id
    act.updated_at  = utcnow()

    assignee_name = None
    if analyst_user_id:
        assignee = db.get(User, analyst_user_id)
        assignee_name = assignee.display_name if assignee else None

        # Notification to the designated analyst
        notify_project(
            db,
            project_id=project_id,
            sender_id=assigned_by_user_id,
            recipient_ids=[analyst_user_id],
            type="dc_assigned",
            object_type="dom_activation",
            object_id=dc_anchor_id,
            message=f"DC '{dc_anchor_id}' has been assigned to you.",
        )

    return {
        "dc_anchor_id": dc_anchor_id,
        "assigned_to":  analyst_user_id,
        "assignee_name": assignee_name,
    }


def notify_dc_modified(
    db: Session,
    *,
    project_id: int,
    dc_anchor_id: str,
    modified_by_user_id: int,
) -> int:
    """
    Emits a 'dc_modified' notification to the analyst responsible for the DC
    if they are different from the author of the modification.

    Returns: number of notifications created
    """
    from core.models import DOMActivation
    from core.auth import notify_project

    act = (
        db.query(DOMActivation)
        .filter(
            DOMActivation.project_id == project_id,
            DOMActivation.dom_node_id == dc_anchor_id,
        )
        .first()
    )
    if not act or not act.assigned_to:
        return 0

    return notify_project(
        db,
        project_id=project_id,
        sender_id=modified_by_user_id,
        recipient_ids=[act.assigned_to],
        type="dc_modified",
        object_type="dom_activation",
        object_id=dc_anchor_id,
        message=f"DC '{dc_anchor_id}' you are responsible for has been modified.",
    )
