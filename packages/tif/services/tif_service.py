"""
tif_service — Temporal Intelligence Framework Phase 1 (v0.23)

Implements:
  - record_signal_revision()       : create a SignalRevision record
  - create_projection()            : analyst creates a FutureProjection for a DC
  - realize_projection()           : fill in realized_state when horizon arrives
  - compute_dc_metrics()           : compute Phase 1 sliding window metrics
  - get_tif_summary()              : compact summary for a DC anchor
  - get_project_tif_overview()     : all DC anchors with their latest window
  - detect_silent_drift()          : identify DCs drifting without tension flags
"""
from core.timeutil import utcnow

from typing import TYPE_CHECKING

if TYPE_CHECKING:  # annotations only
    from core.models import SignalRevision, FutureProjection

import json
from core.ai_json import safe_json_field
import logging
import statistics
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy.orm import Session

from core.models.citizenship.dc_state import DC_STATUS_RANK as _STATUS_RANK
from core.temporal import as_datetime, signal_day, signal_stated_day
from packages.dc_dashboard.services.state_service import history_day

logger = logging.getLogger("strada.tif")


# ── Signal Revision ───────────────────────────────────────────────────────────

def record_signal_revision(
    db: Session,
    *,
    signal_id: int,
    project_id: int,
    revised_by: Optional[int],
    revision_type: str,
    field_changed: str,
    old_value: Optional[str],
    new_value: Optional[str],
    knowledge_date: Optional[datetime] = None,
    revision_reason: Optional[str] = None,
) -> "SignalRevision":
    """
    Create an immutable SignalRevision record.

    revision_type must be one of:
      late_arrival_fact             — factual correction from new document
      analytical_reinterpretation   — analyst reclassification, same facts
    """
    from core.models import SignalRevision

    if revision_type not in ("late_arrival_fact", "analytical_reinterpretation"):
        raise ValueError(f"Invalid revision_type: {revision_type}")

    rev = SignalRevision(
        signal_id       = signal_id,
        project_id      = project_id,
        revised_by      = revised_by,
        revision_type   = revision_type,
        field_changed   = field_changed,
        old_value       = str(old_value) if old_value is not None else None,
        new_value       = str(new_value) if new_value is not None else None,
        knowledge_date  = knowledge_date or utcnow(),
        revision_reason = revision_reason,
    )
    db.add(rev)
    db.flush()
    logger.info(
        "SignalRevision created: signal=%d type=%s field=%s",
        signal_id, revision_type, field_changed,
    )
    return rev


def get_signal_revisions(
    db: Session,
    *,
    signal_id: int,
    project_id: int,
) -> list[dict]:
    """All revisions for a given signal, chronological."""
    from core.models import SignalRevision
    revs = (
        db.query(SignalRevision)
        .filter(
            SignalRevision.signal_id  == signal_id,
            SignalRevision.project_id == project_id,
        )
        .order_by(SignalRevision.revised_at.asc())
        .all()
    )
    return [_rev_to_dict(r) for r in revs]


# ── Future Projections ────────────────────────────────────────────────────────

def create_projection(
    db: Session,
    *,
    project_id: int,
    dc_anchor_id: str,
    analyst_id: Optional[int],
    horizon_periods: int,
    projected_state: dict,
    projection_basis: Optional[str] = None,
    horizon_date: Optional[datetime] = None,
    native_id: Optional[int] = None,
) -> "FutureProjection":
    """
    Analyst creates a forward projection for a DC anchor.

    projected_state mirrors DCStateIndicator structure:
      {"ppsd": "partially_met", "budget": "funded", "roadmap": "in_progress", "do_cycle": "..."}
      ("ppsd" is a commitment status: met / partially_met / not_met)
    """
    from core.models import FutureProjection

    # Validate dc_anchor_id exists in project DOMActivation before INSERT
    # (FK constraint: dc_anchor_id must reference an existing DOM node AND be active)
    from core.models import DOMActivation as _DA, DOMNode as _DN
    # 1. Check the DOM node exists in the taxonomy
    dom_node = db.query(_DN).filter(_DN.id == dc_anchor_id).first()
    if not dom_node:
        raise ValueError(
            f"DC anchor '{dc_anchor_id}' does not exist in the DOM taxonomy. "
            f"Only valid DOM Data Capability IDs can be used for TIF projections."
        )
    # 2. Check it is activated in this project
    activation = db.query(_DA).filter(
        _DA.project_id  == project_id,
        _DA.dom_node_id == dc_anchor_id,
    ).first()
    if not activation:
        raise ValueError(
            f"DC anchor '{dc_anchor_id}' is not activated in project {project_id}. "
            f"Activate the DC in the Data Capabilities screen before creating a TIF projection."
        )

    proj = FutureProjection(
        project_id       = project_id,
        dc_anchor_id     = dc_anchor_id,
        analyst_id       = analyst_id,
        horizon_periods  = horizon_periods,
        horizon_date     = horizon_date,
        projected_state  = json.dumps(projected_state),
        projection_basis = projection_basis,
        native_id        = native_id,
    )
    db.add(proj)
    db.flush()
    logger.info(
        "FutureProjection created: dc=%s horizon=%d project=%d",
        dc_anchor_id, horizon_periods, project_id,
    )
    return proj


def realize_projection(
    db: Session,
    *,
    projection_id: int,
    project_id: int,
    realized_state: dict,
) -> Optional["FutureProjection"]:
    """
    Fill in the realized state for a past projection.
    Computes accuracy_score automatically.
    """
    from core.models import FutureProjection

    proj = db.query(FutureProjection).filter(
        FutureProjection.id         == projection_id,
        FutureProjection.project_id == project_id,
    ).first()

    if not proj or proj.realized_state:
        return None  # not found or already realized

    proj.realized_state = json.dumps(realized_state)
    proj.realized_at    = utcnow()

    # Compute accuracy: dimension-by-dimension match
    try:
        projected = safe_json_field(proj.projected_state, default={}, expect_type=dict)
        accuracy  = _compute_state_accuracy(projected, realized_state)
        proj.accuracy_score = accuracy
    except Exception:
        proj.accuracy_score = None

    db.flush()
    return proj


def get_projections(
    db: Session,
    *,
    project_id: int,
    dc_anchor_id: Optional[str] = None,
    include_realized: bool = True,
    limit: int = 50,
) -> list[dict]:
    """List projections for a project, optionally filtered by DC."""
    from core.models import FutureProjection
    q = db.query(FutureProjection).filter(
        FutureProjection.project_id == project_id
    )
    if dc_anchor_id:
        q = q.filter(FutureProjection.dc_anchor_id == dc_anchor_id)
    if not include_realized:
        q = q.filter(FutureProjection.realized_state.is_(None))
    projections = q.order_by(FutureProjection.projected_at.desc()).limit(limit).all()
    return [_proj_to_dict(p) for p in projections]


# ── Phase 1 Metrics Computation ───────────────────────────────────────────────

def compute_dc_metrics(
    db: Session,
    *,
    project_id: int,
    dc_anchor_id: str,
    window_n: Optional[int] = None,
) -> dict:
    """
    Compute Phase 1 TIF metrics for a single DC anchor.

    Returns a dict suitable for creating/updating DCPerformanceWindow.
    Writes the record to the DB.
    """
    from core.models import (
        Project, SignalRevision, FutureProjection,
        SignalTension, Signal, DCPerformanceWindow, DC_CATEGORY_DEFAULT_N,
    )

    project = db.query(Project).filter(Project.id == project_id).first()
    n = window_n or getattr(project, "tif_window_n", None) or DC_CATEGORY_DEFAULT_N

    # ── 1. Predictive accuracy ────────────────────────────────────────────────
    realized = (
        db.query(FutureProjection)
        .filter(
            FutureProjection.project_id  == project_id,
            FutureProjection.dc_anchor_id == dc_anchor_id,
            FutureProjection.accuracy_score.isnot(None),
        )
        .order_by(FutureProjection.realized_at.desc())
        .limit(n)
        .all()
    )
    predictive_accuracy = None
    if realized:
        predictive_accuracy = round(
            statistics.mean(p.accuracy_score for p in realized), 3
        )

    # ── 2. Stability index ────────────────────────────────────────────────────
    # Uses DCStateHistory: std_dev of indicator values over last N records
    from core.models import DCStateHistory
    histories = (
        db.query(DCStateHistory)
        .filter(
            DCStateHistory.project_id   == project_id,
            DCStateHistory.dc_anchor_id == dc_anchor_id,
            DCStateHistory.dimension    == "ppsd",
        )
        .order_by(DCStateHistory.changed_at.desc())
        .limit(n * 4)
        .all()
    )
    # On the organisation's timeline (effective_on), not the order the changes were recorded in
    histories.sort(key=history_day, reverse=True)
    stability_index = None
    if len(histories) >= 2:
        scores = [_STATUS_RANK[h.new_value] for h in histories if h.new_value in _STATUS_RANK]
        if len(scores) >= 2:
            stdev = statistics.stdev(scores)
            scale = 3  # 0–3 range
            stability_index = round(max(0.0, 1 - stdev / scale), 3)

    # ── 3. Silent drift detection ─────────────────────────────────────────────
    # Condition: indicator trend consistently degrades but no active tension
    silent_drift = False
    if len(histories) >= 3:
        recent = [_STATUS_RANK[h.new_value] for h in histories[:6] if h.new_value in _STATUS_RANK]
        # Consistent degradation: each value <= previous
        if len(recent) >= 3 and all(recent[i] <= recent[i-1] for i in range(1, len(recent))):
            # Check no active tension
            tension_count = (
                db.query(SignalTension)
                .filter(
                    SignalTension.project_id  == project_id,
                    SignalTension.dc_anchor_id == dc_anchor_id,
                    SignalTension.status       == "active",
                )
                .count()
            )
            if tension_count == 0:
                silent_drift = True

    # ── 4. Revision rates ─────────────────────────────────────────────────────
    cutoff = utcnow() - timedelta(days=n * 90)  # N quarters
    revisions = (
        db.query(SignalRevision)
        .filter(
            SignalRevision.project_id == project_id,
            SignalRevision.revised_at >= cutoff,
        )
        .join(Signal, SignalRevision.signal_id == Signal.id)
        .filter(Signal.dc_anchor_id == dc_anchor_id)
        .all()
    )
    total_signals = (
        db.query(Signal)
        .filter(
            Signal.project_id   == project_id,
            Signal.dc_anchor_id == dc_anchor_id,
            Signal.status.in_(["validated", "reformulated"]),
        )
        .count()
    )

    factual_rate      = None
    interpretive_rate = None
    if total_signals > 0:
        factual      = sum(1 for r in revisions if r.revision_type == "late_arrival_fact")
        interpretive = sum(1 for r in revisions if r.revision_type == "analytical_reinterpretation")
        factual_rate      = round(factual      / total_signals, 3)
        interpretive_rate = round(interpretive / total_signals, 3)

    # ── Persist to DCPerformanceWindow ────────────────────────────────────────
    window = DCPerformanceWindow(
        project_id                 = project_id,
        dc_anchor_id               = dc_anchor_id,
        window_n                   = n,
        predictive_accuracy        = predictive_accuracy,
        stability_index            = stability_index,
        silent_drift               = silent_drift,
        factual_revision_rate      = factual_rate,
        interpretive_revision_rate = interpretive_rate,
    )
    db.add(window)
    db.flush()

    return {
        "dc_anchor_id":              dc_anchor_id,
        "window_n":                  n,
        "predictive_accuracy":       predictive_accuracy,
        "stability_index":           stability_index,
        "silent_drift":              silent_drift,
        "factual_revision_rate":     factual_rate,
        "interpretive_revision_rate": interpretive_rate,
    }


def compute_all_dc_metrics(db: Session, *, project_id: int) -> list[dict]:
    """
    Compute Phase 1 metrics for all DC anchors with validated signals.
    Called by the SDRI page or on-demand from the TIF dashboard.
    """
    from core.models import Signal
    from sqlalchemy import distinct

    anchors = (
        db.query(distinct(Signal.dc_anchor_id))
        .filter(
            Signal.project_id == project_id,
            Signal.status.in_(["validated", "reformulated"]),
            Signal.dc_anchor_id.isnot(None),
        )
        .all()
    )

    results = []
    for (anchor_id,) in anchors:
        try:
            metrics = compute_dc_metrics(db, project_id=project_id, dc_anchor_id=anchor_id)
            results.append(metrics)
        except Exception as e:
            logger.warning("TIF compute failed for dc=%s: %s", anchor_id, e)

    db.commit()
    return results


def get_tif_summary(
    db: Session,
    *,
    project_id: int,
    dc_anchor_id: str,
) -> dict:
    """
    Latest computed metrics for a DC anchor — for dashboard display.
    """
    from core.models import DCPerformanceWindow, FutureProjection

    latest = (
        db.query(DCPerformanceWindow)
        .filter(
            DCPerformanceWindow.project_id  == project_id,
            DCPerformanceWindow.dc_anchor_id == dc_anchor_id,
        )
        .order_by(DCPerformanceWindow.computed_at.desc())
        .first()
    )

    open_projections = (
        db.query(FutureProjection)
        .filter(
            FutureProjection.project_id   == project_id,
            FutureProjection.dc_anchor_id  == dc_anchor_id,
            FutureProjection.realized_state.is_(None),
        )
        .count()
    )

    if not latest:
        return {
            "dc_anchor_id":       dc_anchor_id,
            "has_metrics":        False,
            "open_projections":   open_projections,
        }

    return {
        "dc_anchor_id":              dc_anchor_id,
        "has_metrics":               True,
        "computed_at":               latest.computed_at.isoformat()[:10],
        "window_n":                  latest.window_n,
        "predictive_accuracy":       latest.predictive_accuracy,
        "stability_index":           latest.stability_index,
        "silent_drift":              latest.silent_drift,
        "factual_revision_rate":     latest.factual_revision_rate,
        "interpretive_revision_rate": latest.interpretive_revision_rate,
        "open_projections":          open_projections,
    }


def get_project_tif_overview(db: Session, *, project_id: int) -> dict:
    """
    Project-level TIF overview: silent drift count, avg accuracy, avg stability.
    Used by the SDRI dashboard TIF tab.
    """
    from core.models import DCPerformanceWindow, FutureProjection
    from sqlalchemy import func

    # Get latest window per DC
    subq = (
        db.query(
            DCPerformanceWindow.dc_anchor_id,
            func.max(DCPerformanceWindow.computed_at).label("latest"),
        )
        .filter(DCPerformanceWindow.project_id == project_id)
        .group_by(DCPerformanceWindow.dc_anchor_id)
        .subquery()
    )
    windows = (
        db.query(DCPerformanceWindow)
        .join(subq, (DCPerformanceWindow.dc_anchor_id == subq.c.dc_anchor_id) &
                    (DCPerformanceWindow.computed_at   == subq.c.latest))
        .filter(DCPerformanceWindow.project_id == project_id)
        .all()
    )

    if not windows:
        return {"dc_count": 0, "computed": False}

    silent_drift_count = sum(1 for w in windows if w.silent_drift)
    accuracies   = [w.predictive_accuracy  for w in windows if w.predictive_accuracy  is not None]
    stabilities  = [w.stability_index      for w in windows if w.stability_index      is not None]

    open_projections = (
        db.query(FutureProjection)
        .filter(
            FutureProjection.project_id  == project_id,
            FutureProjection.realized_state.is_(None),
        )
        .count()
    )

    return {
        "dc_count":           len(windows),
        "computed":           True,
        "silent_drift_count": silent_drift_count,
        "silent_drift_rate":  round(silent_drift_count / len(windows), 3) if windows else 0,
        "avg_accuracy":       round(statistics.mean(accuracies),  3) if accuracies  else None,
        "avg_stability":      round(statistics.mean(stabilities), 3) if stabilities else None,
        "open_projections":   open_projections,
        "last_computed":      max(w.computed_at for w in windows).isoformat()[:16],
    }


# ── Private helpers ───────────────────────────────────────────────────────────

def _compute_state_accuracy(projected: dict, realized: dict) -> float:
    """
    Dimension-by-dimension accuracy between two DC state dicts.
    Returns 0.0–1.0.
    """
    # Ordered values for each dimension — distance = |projected_rank - realized_rank|
    dimension_scales = {
        "ppsd":     ["unknown", "not_met", "partially_met", "met"],
        "budget":   ["unknown", "unfunded", "partial", "funded"],
        "roadmap":  ["unknown", "not_started", "planned", "in_progress", "delayed", "completed"],
        "do_cycle": ["unknown", "impact_assessed", "analysis_completed",
                     "evidences_demonstrated", "plan_established", "plan_transmitted"],
    }

    scores = []
    for dim, scale in dimension_scales.items():
        p_val = projected.get(dim, "unknown")
        r_val = realized.get(dim, "unknown")
        if p_val == r_val:
            scores.append(1.0)
        elif p_val in scale and r_val in scale:
            max_dist = len(scale) - 1
            dist = abs(scale.index(p_val) - scale.index(r_val))
            scores.append(max(0.0, 1 - dist / max_dist))
        else:
            scores.append(0.5)  # unknown values get partial credit

    return round(statistics.mean(scores), 3) if scores else 0.0



# ── TIF Phase 2 Metrics ───────────────────────────────────────────────────────

def compute_response_velocity(
    db,
    *,
    project_id: int,
    dc_anchor_id: str,
    window_n: int,
) -> Optional[float]:
    """
    Response Velocity — median days between signal validation and first
    observable trajectory inflection on the same DC anchor.

    A 'trajectory inflection' is detected when DCStateHistory records a
    value improvement (commitment status getting better) within N*90 days of a validated
    degradation signal on the same DC.

    Returns median days, or None if insufficient data.
    """
    from core.models import Signal, DCStateHistory

    cutoff = utcnow() - timedelta(days=window_n * 90)

    # Degradation signals about the window. Each sits where its validity places it on the
    # organisation's timeline (core/temporal.py), not where it was loaded; undated signals are out.
    candidates = (
        db.query(Signal)
        .filter(
            Signal.project_id   == project_id,
            Signal.dc_anchor_id == dc_anchor_id,
            Signal.direction    == "degradation",
            Signal.status.in_(["validated", "reformulated"]),
        )
        .all()
    )
    degradation_signals = sorted(
        ((as_datetime(signal_day(s)), s) for s in candidates if signal_day(s)),
        key=lambda p: p[0],
    )
    degradation_signals = [p for p in degradation_signals if p[0] >= cutoff]

    if not degradation_signals:
        return None

    # Commitment status ordinal map (journal rows from before m094 are not in it: rank 0 on both sides)
    status_rank = _STATUS_RANK

    velocity_days = []
    # PERF: all per-signal queries below scan the same (project, dc_anchor, ppsd)
    # history with only the time window differing. Load it once, filter in memory.
    _all_hist = sorted(
        db.query(DCStateHistory)
        .filter(
            DCStateHistory.project_id   == project_id,
            DCStateHistory.dc_anchor_id == dc_anchor_id,
            DCStateHistory.dimension    == "ppsd",
        )
        .all(),
        key=history_day,
    )
    for sig_date, _sig in degradation_signals:
        window_end = sig_date + timedelta(days=window_n * 90)
        # First PPSD improvement after this signal, on the same timeline
        improvements = [
            h for h in _all_hist
            if history_day(h) is not None
            and history_day(h) > sig_date
            and history_day(h) <= window_end
        ]
        for hist in improvements:
            prev_rank = status_rank.get(hist.previous_value, 0)
            new_rank  = status_rank.get(hist.new_value, 0)
            if new_rank > prev_rank:  # genuine improvement
                delta = (history_day(hist) - sig_date).days
                velocity_days.append(delta)
                break  # first inflection per signal only

    if not velocity_days:
        return None

    return round(statistics.median(velocity_days), 1)


def compute_decision_effectiveness(
    db,
    *,
    project_id: int,
    dc_anchor_id: str,
    window_n: int,
) -> dict:
    """
    Decision Effectiveness — for each strategic decision signal (signal_class=decision
    or temporality=planned), compare the DC trajectory BEFORE vs AFTER the decision.

    Counterfactual: linear extrapolation of pre-decision trend as baseline.
    Effectiveness = (realized post-decision slope) - (extrapolated baseline slope)
    Positive = decision had measurable positive impact on trajectory.

    Returns:
        {
          decision_count:      int,
          effective_decisions: int,  # those with positive delta
          avg_effectiveness:   float | None,  # mean delta across decisions
          decisions:           list[dict]     # per-decision detail
        }
    """
    from core.models import Signal, DCStateHistory

    status_rank = _STATUS_RANK
    cutoff = utcnow() - timedelta(days=window_n * 90)

    # Strategic decision signals: class=decision OR temporality=planned. A decision sits on the
    # timeline when it was taken — when its document states it — not when it was loaded.
    candidates = (
        db.query(Signal)
        .filter(
            Signal.project_id   == project_id,
            Signal.dc_anchor_id == dc_anchor_id,
            Signal.status.in_(["validated", "reformulated"]),
        )
        .filter(
            (Signal.signal_class == "decision") |
            (Signal.temporality  == "planned")
        )
        .all()
    )
    decision_signals = sorted(
        ((as_datetime(signal_stated_day(s)), s) for s in candidates if signal_stated_day(s)),
        key=lambda p: p[0],
    )
    decision_signals = [p for p in decision_signals if p[0] >= cutoff]

    all_hist = sorted(
        db.query(DCStateHistory)
        .filter(
            DCStateHistory.project_id   == project_id,
            DCStateHistory.dc_anchor_id == dc_anchor_id,
            DCStateHistory.dimension    == "ppsd",
        )
        .all(),
        key=history_day,
    )

    results = []
    effective_count = 0

    for dec_date, dec in decision_signals:
        pre_window  = timedelta(days=window_n * 45)   # ~N/2 quarters before
        post_window = timedelta(days=window_n * 90)   # N quarters after

        pre_hist  = [h for h in all_hist if dec_date - pre_window <= history_day(h) <= dec_date]
        post_hist = [h for h in all_hist if dec_date <= history_day(h) <= dec_date + post_window]

        # Compute slopes (rank change per day)
        def slope(hist_list):
            """Compute the slope of a linear regression over a list of numeric values."""
            if len(hist_list) < 2:
                return None
            hist_list = [h for h in hist_list if h.new_value in status_rank]
            if len(hist_list) < 2:
                return None
            ranks = [status_rank[h.new_value] for h in hist_list]
            days  = [(history_day(h) - history_day(hist_list[0])).days for h in hist_list]
            if days[-1] == 0:
                return None
            return (ranks[-1] - ranks[0]) / days[-1]

        pre_slope  = slope(pre_hist)
        post_slope = slope(post_hist)

        # Counterfactual: extrapolate pre_slope into post period
        effectiveness = None
        if pre_slope is not None and post_slope is not None:
            effectiveness = round(post_slope - pre_slope, 4)
            if effectiveness > 0:
                effective_count += 1

        results.append({
            "signal_id":     dec.id,
            "decision_date": dec_date.isoformat()[:10],
            "description":   dec.description[:100] if dec.description else "",
            "pre_slope":     pre_slope,
            "post_slope":    post_slope,
            "effectiveness": effectiveness,
        })

    avg_eff = None
    eff_values = [r["effectiveness"] for r in results if r["effectiveness"] is not None]
    if eff_values:
        avg_eff = round(statistics.mean(eff_values), 4)

    return {
        "decision_count":      len(results),
        "effective_decisions": effective_count,
        "avg_effectiveness":   avg_eff,
        "decisions":           results,
    }


def compute_dm_performance_profile(
    db,
    *,
    project_id: int,
    until: datetime = datetime.max,
) -> dict:
    """
    Data Management Performance Profile — 7-dimension aggregation across
    all DC anchors. Produces a radar-chart-ready dict for EXCOM presentation.

    Dimensions (from Pascal Laveaux TIF spec):
      1. Analytical depth      — predictive_accuracy avg
      2. Operational agility   — response_velocity (inverted: shorter = better)
      3. Strategic impact      — decision effectiveness avg
      4. Operational control   — stability_index avg
      5. Governance discipline — factual_revision_rate (lower = better discipline)
      6. Analytical maturity   — interpretive_revision_rate (higher = more learning)
      7. Risk awareness        — 1 - silent_drift_rate

    Each dimension normalized 0.0–1.0. ``until``: the profile as it stood on that date (latest window of each DC
    computed by then), to compare two periods.
    """
    from core.models import DCPerformanceWindow
    from sqlalchemy import func

    # Get latest window per DC
    subq = (
        db.query(
            DCPerformanceWindow.dc_anchor_id,
            func.max(DCPerformanceWindow.computed_at).label("latest"),
        )
        .filter(DCPerformanceWindow.project_id == project_id, DCPerformanceWindow.computed_at <= until)
        .group_by(DCPerformanceWindow.dc_anchor_id)
        .subquery()
    )
    windows = (
        db.query(DCPerformanceWindow)
        .join(subq, (DCPerformanceWindow.dc_anchor_id == subq.c.dc_anchor_id) &
                    (DCPerformanceWindow.computed_at   == subq.c.latest))
        .filter(DCPerformanceWindow.project_id == project_id)
        .all()
    )

    if not windows:
        return {"computed": False, "dc_count": 0}

    def safe_mean(values):
        """Return the mean of a sequence, or default if the sequence is empty."""
        v = [x for x in values if x is not None]
        return round(statistics.mean(v), 3) if v else None

    # 1. Analytical depth — predictive accuracy
    analytical_depth = safe_mean([w.predictive_accuracy for w in windows])

    # 2. Operational agility — velocity inverted (30 days = perfect, >180 days = 0)
    velocities = [w.response_velocity_days for w in windows if w.response_velocity_days is not None]
    if velocities:
        # Normalize: 0 days → 1.0, 180+ days → 0.0
        normalized_vel = [max(0.0, 1.0 - v / 180.0) for v in velocities]
        operational_agility = round(statistics.mean(normalized_vel), 3)
    else:
        operational_agility = None

    # 3. Strategic impact — decision effectiveness (positive = good)
    # Normalize: effectiveness > 0 → scales to 1.0; <= 0 → 0.0
    dec_counts     = [w.decision_count      for w in windows if w.decision_count      is not None]
    effective_decs = [w.effective_decisions  for w in windows if w.effective_decisions  is not None]
    if dec_counts and sum(dec_counts) > 0:
        total_dec = sum(dec_counts)
        total_eff = sum(effective_decs) if effective_decs else 0
        strategic_impact = round(total_eff / total_dec, 3)
    else:
        strategic_impact = None

    # 4. Operational control — stability index
    operational_control = safe_mean([w.stability_index for w in windows])

    # 5. Governance discipline — factual revision rate (lower = better)
    # 0% rate = perfect (1.0), 50%+ = poor (0.0)
    fac_rates = [w.factual_revision_rate for w in windows if w.factual_revision_rate is not None]
    if fac_rates:
        governance_discipline = round(
            statistics.mean([max(0.0, 1.0 - r / 0.5) for r in fac_rates]), 3
        )
    else:
        governance_discipline = None

    # 6. Analytical maturity — interpretive revision rate (higher = more learning, up to 30%)
    # 30%+ rate → 1.0 (very mature); 0% → 0.0
    int_rates = [w.interpretive_revision_rate for w in windows if w.interpretive_revision_rate is not None]
    if int_rates:
        analytical_maturity = round(
            statistics.mean([min(1.0, r / 0.3) for r in int_rates]), 3
        )
    else:
        analytical_maturity = None

    # 7. Risk awareness — 1 - silent drift rate
    silent_drift_count = sum(1 for w in windows if w.silent_drift)
    risk_awareness = round(1.0 - silent_drift_count / len(windows), 3)

    # Global score — weighted average of available dimensions
    dimensions = {
        "analytical_depth":      {"score": analytical_depth,      "weight": 0.15, "label": "Analytical Depth"},
        "operational_agility":   {"score": operational_agility,    "weight": 0.15, "label": "Operational Agility"},
        "strategic_impact":      {"score": strategic_impact,       "weight": 0.20, "label": "Strategic Impact"},
        "operational_control":   {"score": operational_control,    "weight": 0.15, "label": "Operational Control"},
        "governance_discipline": {"score": governance_discipline,  "weight": 0.15, "label": "Governance Discipline"},
        "analytical_maturity":   {"score": analytical_maturity,    "weight": 0.10, "label": "Analytical Maturity"},
        "risk_awareness":        {"score": risk_awareness,         "weight": 0.10, "label": "Risk Awareness"},
    }

    scored = [(d["score"], d["weight"]) for d in dimensions.values() if d["score"] is not None]
    global_score = None
    if scored:
        total_w = sum(w for _, w in scored)
        global_score = round(sum(s * w for s, w in scored) / total_w, 3) if total_w > 0 else None

    return {
        "computed":       True,
        "dc_count":       len(windows),
        "global_score":   global_score,  # 0.0–1.0 — overall DM performance
        "dimensions":     dimensions,
        "silent_drift_count": silent_drift_count,
        "computed_at":    max(w.computed_at for w in windows).isoformat()[:16],
    }


def compute_dc_metrics_phase2(
    db,
    *,
    project_id: int,
    dc_anchor_id: str,
    window_n: Optional[int] = None,
) -> dict:
    """
    Compute Phase 2 TIF metrics for a single DC anchor and update the
    latest DCPerformanceWindow record with velocity and decision effectiveness.
    """
    from core.models import Project, DCPerformanceWindow, DC_CATEGORY_DEFAULT_N

    project = db.query(Project).filter(Project.id == project_id).first()
    n = window_n or getattr(project, "tif_window_n", None) or DC_CATEGORY_DEFAULT_N

    velocity    = compute_response_velocity(db, project_id=project_id,
                                            dc_anchor_id=dc_anchor_id, window_n=n)
    dec_results = compute_decision_effectiveness(db, project_id=project_id,
                                                 dc_anchor_id=dc_anchor_id, window_n=n)

    # Update latest DCPerformanceWindow
    latest = (
        db.query(DCPerformanceWindow)
        .filter(
            DCPerformanceWindow.project_id   == project_id,
            DCPerformanceWindow.dc_anchor_id == dc_anchor_id,
        )
        .order_by(DCPerformanceWindow.computed_at.desc())
        .first()
    )

    if latest:
        latest.response_velocity_days = velocity
        latest.decision_count         = dec_results["decision_count"]
        latest.effective_decisions    = dec_results["effective_decisions"]
        db.flush()

    return {
        "dc_anchor_id":        dc_anchor_id,
        "response_velocity_days": velocity,
        "decision_count":      dec_results["decision_count"],
        "effective_decisions": dec_results["effective_decisions"],
        "avg_effectiveness":   dec_results["avg_effectiveness"],
        "decisions":           dec_results["decisions"],
    }


def compute_all_dc_metrics_phase2(db, *, project_id: int) -> dict:
    """
    Compute Phase 2 metrics for all DC anchors, then compute the
    DM Performance Profile.
    """
    from core.models import Signal
    from sqlalchemy import distinct

    anchors = (
        db.query(distinct(Signal.dc_anchor_id))
        .filter(
            Signal.project_id == project_id,
            Signal.status.in_(["validated", "reformulated"]),
            Signal.dc_anchor_id.isnot(None),
        )
        .all()
    )

    dc_results = []
    for (anchor_id,) in anchors:
        try:
            result = compute_dc_metrics_phase2(
                db, project_id=project_id, dc_anchor_id=anchor_id
            )
            dc_results.append(result)
        except Exception as e:
            logger.warning("TIF Phase 2 compute failed for dc=%s: %s", anchor_id, e)

    db.commit()

    profile = compute_dm_performance_profile(db, project_id=project_id)

    return {
        "dc_results": dc_results,
        "profile":    profile,
    }


def _rev_to_dict(r: "SignalRevision") -> dict:
    return {
        "id":             r.id,
        "signal_id":      r.signal_id,
        "revised_at":     r.revised_at.isoformat() if r.revised_at else None,
        "revised_by":     r.revised_by,
        "revision_type":  r.revision_type,
        "field_changed":  r.field_changed,
        "old_value":      r.old_value,
        "new_value":      r.new_value,
        "knowledge_date": r.knowledge_date.isoformat() if r.knowledge_date else None,
        "revision_reason": r.revision_reason,
    }


def _proj_to_dict(p: "FutureProjection") -> dict:
    return {
        "id":              p.id,
        "project_id":      p.project_id,
        "dc_anchor_id":    p.dc_anchor_id,
        "native_id":       getattr(p, "native_id", None),
        "projected_at":    p.projected_at.isoformat()[:16] if p.projected_at else None,
        "analyst_id":      p.analyst_id,
        "horizon_periods": p.horizon_periods,
        "horizon_date":    p.horizon_date.isoformat()[:10] if p.horizon_date else None,
        "projected_state": safe_json_field(p.projected_state, default={}, expect_type=dict),
        "projection_basis": p.projection_basis,
        "realized_state":  safe_json_field(p.realized_state, default=None) if p.realized_state else None,
        "realized_at":     p.realized_at.isoformat()[:10] if p.realized_at else None,
        "accuracy_score":  p.accuracy_score,
    }


def get_tif_metrics_full(db: Session, *, project_id: int) -> list[dict]:
    """
    Full DOM DC hierarchy for TIF Metrics DC tab.

    Returns ALL DOM nodes (macro_process + l2_capability + l3_sub_capability)
    in depth-first order, each carrying:
      - active: bool (DOMActivation)
      - has_metrics: bool (DCPerformanceWindow exists for this DC)
      - metrics dict (predictive_accuracy, stability_index, etc.)
        → populated only when has_metrics=True; None otherwise

    Inactive DC → italic label, N/A on metric cols.
    Active + no metrics → normal label, N/A on metric cols.
    Has metrics → full metric data.

    v0.46 — DC Table Horizontal Design spec.
    """
    from sqlalchemy import func
    from core.models import (
        DOMNode, DOMActivation, DCPerformanceWindow,
    )

    # ── Activation index ──────────────────────────────────────────────────────
    active_ids: set = {
        act.dom_node_id
        for act in db.query(DOMActivation).filter(
            DOMActivation.project_id == project_id,
            DOMActivation.active == True,
        ).all()
    }

    # ── Latest DCPerformanceWindow per DC ────────────────────────────────────
    subq = (
        db.query(
            DCPerformanceWindow.dc_anchor_id,
            func.max(DCPerformanceWindow.computed_at).label("latest"),
        )
        .filter(DCPerformanceWindow.project_id == project_id)
        .group_by(DCPerformanceWindow.dc_anchor_id)
        .subquery()
    )
    windows = (
        db.query(DCPerformanceWindow)
        .join(subq,
              (DCPerformanceWindow.dc_anchor_id == subq.c.dc_anchor_id) &
              (DCPerformanceWindow.computed_at   == subq.c.latest))
        .filter(DCPerformanceWindow.project_id == project_id)
        .all()
    )
    metrics_map: dict[str, dict] = {}
    for w in windows:
        metrics_map[w.dc_anchor_id] = {
            "predictive_accuracy":       w.predictive_accuracy,
            "stability_index":           w.stability_index,
            "silent_drift":              w.silent_drift,
            "factual_revision_rate":     w.factual_revision_rate,
            "interpretive_revision_rate": w.interpretive_revision_rate,
            "response_velocity_days":    w.response_velocity_days,
            "decision_count":            w.decision_count,
            "effective_decisions":       w.effective_decisions,
        }

    # ── Full DOM tree — depth-first ───────────────────────────────────────────
    all_dom_raw = (
        db.query(DOMNode)
        .filter(DOMNode.level.in_(["macro_process", "l2_capability", "l3_sub_capability"]))
        .order_by(DOMNode.sort_order)
        .all()
    )
    children: dict = {}
    macros: list = []
    for n in all_dom_raw:
        if n.level == "macro_process":
            macros.append(n)
        else:
            children.setdefault(n.parent_id, []).append(n)

    ordered: list = []
    for macro in macros:
        ordered.append(macro)
        for l1 in children.get(macro.id, []):
            ordered.append(l1)
            for l2 in children.get(l1.id, []):
                ordered.append(l2)

    result = []
    for node in ordered:
        m = metrics_map.get(node.id)
        result.append({
            "dc_id":       node.id,
            "dc_name":     node.label_en or node.id,
            "dc_level":    node.level,
            "parent_id":   node.parent_id,
            "active":      node.id in active_ids,
            "has_metrics": m is not None,
            "metrics":     m,
        })
    return result
