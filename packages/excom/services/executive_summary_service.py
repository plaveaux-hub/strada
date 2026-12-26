"""
executive_summary_service — FR-02-01/02/03: Automatic executive summary.

Generates a structured executive summary for ExCom, aggregating:
  - DC portfolio health (PPSD state, trends, DO Cycle)
  - Active tensions count
  - Matrix scoring coverage
  - Signal activity in current collection run
  - Inter-cycle comparison (movements since last closed run)

Template-based — no LLM required. Computable in <2s.

Public API:
    get_executive_summary(db, project_id, thresholds=None) -> dict
"""

import logging
from typing import Optional

from sqlalchemy import func
from sqlalchemy.orm import Session
from packages.dc_dashboard.services.state_service import (
    get_dc_states_batch,
    get_native_states_batch,
    get_native_trends_batch,
    get_ppsd_trends_batch,
)

logger = logging.getLogger("strada.excom")

# ── Default thresholds for overall_status determination ───────────────────────

DEFAULT_THRESHOLDS = {
    "red_degrading_critical_dcs": 1,    # ≥ N critical DCs degrading → red
    "red_unresolved_tensions": 3,        # ≥ N unresolved tensions → red
    "amber_degrading_dcs": 1,            # ≥ N DCs degrading → amber
    "amber_unresolved_tensions": 1,      # ≥ N unresolved tensions → amber
    "amber_matrix_coverage_pct": 60,     # < N% matrices scored → amber
}


# ── Commitment status mapping (for health score) ─────────────────────────────
# 100 = the commitment wanted by management is met. "unknown" (not assessed) scores 0 and,
# when nothing at all is assessed, the component is left out of the health score.

_COMMITMENT_SCORE = {"met": 100, "partially_met": 50, "not_met": 0, "unknown": 0}
_ASSESSED = ("met", "partially_met", "not_met")

_TREND_LABELS = {
    "up": "improvement", "down": "degradation",
    "stable": "stable", "new": "new assessment", "unknown": "unknown",
}


# ── Public API ────────────────────────────────────────────────────────────────

def get_executive_summary(
    db: Session,
    *,
    project_id: int,
    thresholds: Optional[dict] = None,
    lang: str = "fr",
) -> dict:
    """
    Compute the executive summary for a project.

    Returns:
        {
            overall_status:   'green' | 'amber' | 'red',
            headline:         str — 1-line summary,
            dc_portfolio:     {total, improving, degrading, stable, new_assessment},
            tensions:         {active, resolved_this_cycle},
            matrix_coverage:  {scored_pct, unscored_cells},
            signals:          {validated_this_cycle, strong_this_cycle},
            movements:        [str] — changes since last closed run,
            alerts:           [str] — attention points,
            next_actions:     [str] — suggested actions,
            health_scores:    {mean, worst_5: [{dc_id, dc_label, score, trend}]},
            comparison:       {available: bool, previous_run_label, deltas: {...}},
        }
    """
    from core.models import (
        DOMActivation, SignalTension, Signal,
        CollectionRun, ProjectEdge,
    )
    thr = {**DEFAULT_THRESHOLDS, **(thresholds or {})}

    # ── 1. Active DC portfolio ────────────────────────────────────────────
    activations = (
        db.query(DOMActivation.dom_node_id)
        .filter(
            DOMActivation.project_id == project_id,
            DOMActivation.active == True,
        )
        .all()
    )
    dc_ids = [a[0] for a in activations]
    # V75-7b (per native, no aggregate): an anchor with natives is replaced by its natives, each its own unit
    unit_list, nba = _portfolio_units(db, project_id, dc_ids)
    total_dcs = len(unit_list)
    dc_states, ppsd_trends = _unit_states_and_trends(db, project_id, unit_list)

    # Classify DCs by trend direction
    counts = {"up": 0, "down": 0, "stable": 0, "new": 0}
    health_scores = []

    _health_pre = _health_precompute(db, project_id, nba) if unit_list else None
    for u in unit_list:
        key = u["key"]
        state = dc_states.get(key, {})
        trends = ppsd_trends.get(key, {})
        dc_trend = _unit_trend(trends)
        counts[dc_trend] += 1
        hs = _compute_dc_health_score(db, project_id, key, state, trends, pre=_health_pre,
                                      edge_keys=u["anchor_ids"])
        health_scores.append({
            "dc_id": u["anchor_ids"][0] if u["kind"] == "native" else key,
            "unit_key": key,
            "native_id": u["native_id"],
            "dc_label": state.get("dc_label", key),
            "score": hs,
            "trend": dc_trend,
        })
    improving, degrading, stable, new_assessment = counts["up"], counts["down"], counts["stable"], counts["new"]

    health_scores.sort(key=lambda x: x["score"])
    mean_health = round(sum(h["score"] for h in health_scores) / max(len(health_scores), 1))

    # ── 2. Tensions ───────────────────────────────────────────────────────
    active_tensions = (
        db.query(func.count(SignalTension.id))
        .filter(
            SignalTension.project_id == project_id,
            SignalTension.status == "active",
        )
        .scalar()
    ) or 0

    # ── 3. Matrix coverage ────────────────────────────────────────────────
    total_edges = (
        db.query(func.count(ProjectEdge.id))
        .filter(ProjectEdge.project_id == project_id)
        .scalar()
    ) or 0

    scored_edges = (
        db.query(func.count(ProjectEdge.id))
        .filter(
            ProjectEdge.project_id == project_id,
            ProjectEdge.impact.isnot(None),
        )
        .scalar()
    ) or 0

    scored_pct = round(scored_edges / max(total_edges, 1) * 100)
    unscored_cells = total_edges - scored_edges

    # ── 4. Signals in current cycle ───────────────────────────────────────
    active_run = (
        db.query(CollectionRun)
        .filter(
            CollectionRun.project_id == project_id,
            CollectionRun.status == "active",          # draft | active | closed (was "open": never matched)
        )
        .order_by(CollectionRun.created_at.desc())
        .first()
    )

    validated_this_cycle = 0
    strong_this_cycle = 0
    if active_run:
        validated_this_cycle = (
            db.query(func.count(Signal.id))
            .filter(
                Signal.project_id == project_id,
                Signal.status == "validated",
                Signal.created_at >= active_run.created_at,
            )
            .scalar()
        ) or 0
        strong_this_cycle = (
            db.query(func.count(Signal.id))
            .filter(
                Signal.project_id == project_id,
                Signal.status == "validated",
                Signal.assertion_type == "declarative",
                Signal.created_at >= active_run.created_at,
            )
            .scalar()
        ) or 0

    # ── 5. Inter-cycle comparison ─────────────────────────────────────────
    comparison = _build_inter_cycle_comparison(
        db, project_id=project_id, current_run=active_run,
    )

    # ── 6. Status determination ───────────────────────────────────────────
    # Count "critical" DCs = those linked to critical/highly_significant BT edges
    critical_degrading = sum(
        1 for h in health_scores
        if h["trend"] == "down" and h["score"] < 50
    )

    if (critical_degrading >= thr["red_degrading_critical_dcs"]
            or active_tensions >= thr["red_unresolved_tensions"]):
        overall_status = "red"
    elif (degrading >= thr["amber_degrading_dcs"]
            or active_tensions >= thr["amber_unresolved_tensions"]
            or scored_pct < thr["amber_matrix_coverage_pct"]
            or any(h["score"] < 40 for h in health_scores)):          # never green above a "critical condition"
        overall_status = "amber"
    else:
        overall_status = "green"

    # ── 7. Build headline, alerts, actions ────────────────────────────────
    headline = _build_headline(
        improving=improving, degrading=degrading, stable=stable,
        new_assessment=new_assessment, active_tensions=active_tensions,
        lang=lang,
    )

    alerts = _build_alerts(
        health_scores=health_scores, active_tensions=active_tensions,
        scored_pct=scored_pct, dc_states=dc_states, lang=lang,
    )

    next_actions = _build_next_actions(
        alerts=alerts, scored_pct=scored_pct,
        active_tensions=active_tensions, lang=lang,
    )

    movements = comparison.get("movements", [])

    return {
        "overall_status": overall_status,
        "headline": headline,
        "dc_portfolio": {
            "total": total_dcs,
            "improving": improving,
            "degrading": degrading,
            "stable": stable,
            "new_assessment": new_assessment,
        },
        "tensions": {
            "active": active_tensions,
            "resolved_this_cycle": comparison.get("tensions_resolved", 0),
        },
        "matrix_coverage": {
            "scored_pct": scored_pct,
            "unscored_cells": unscored_cells,
        },
        "signals": {
            "validated_this_cycle": validated_this_cycle,
            "strong_this_cycle": strong_this_cycle,
        },
        "movements": movements,
        "alerts": alerts,
        "next_actions": next_actions,
        "health_scores": {
            "mean": mean_health,
            "worst_5": health_scores[:5],
        },
        "comparison": comparison,
        "thresholds_used": thr,
    }


# ── FR-04-01: DC Health Score ─────────────────────────────────────────────────

def _portfolio_units(db: Session, project_id: int, dc_ids: list) -> tuple:
    """(units, natives by anchor) of the active anchors — V75-7b. A mocked or unusual session yields the anchors."""
    from packages.dc_dashboard.services import unit_service as us
    try:
        nba = us.natives_by_anchor(db, project_id, dc_ids)
        if not isinstance(nba, dict):
            nba = {}
    except Exception:
        nba = {}
    return us.units(db, project_id, dc_ids, nba=nba), nba


def _unit_states_and_trends(db: Session, project_id: int, unit_list: list) -> tuple:
    """({unit key: state}, {unit key: trends}) — anchors read as before, natives on their own rows."""
    anchors = [u["key"] for u in unit_list if u["kind"] == "anchor"]
    natives = [u for u in unit_list if u["kind"] == "native"]
    states = get_dc_states_batch(db, project_id=project_id, dc_anchor_ids=anchors) if anchors else {}
    trends = get_ppsd_trends_batch(db, project_id=project_id, dc_anchor_ids=anchors) if anchors else {}
    if natives:
        states = {**states, **get_native_states_batch(db, project_id=project_id, native_units=natives)}
        trends = {**trends, **get_native_trends_batch(db, project_id=project_id,
                                                      native_ids=[u["native_id"] for u in natives])}
    return states, trends


def _unit_trend(trends: dict) -> str:
    """all up = improving, all down = degrading, nothing assessed twice = new, else stable (mixed)."""
    vals = [v for v in trends.values() if v != "unknown"]
    if not vals or all(v == "new" for v in vals):
        return "new"
    if all(v == "up" for v in vals):
        return "up"
    if all(v == "down" for v in vals):
        return "down"
    return "stable"


def _health_precompute(db: Session, project_id: int, nba: Optional[dict] = None) -> Optional[dict]:
    """Counts every DC health score needs, read once for the whole project instead of three
    queries per DC: active tensions per DC, and matrix cells (total / scored) per node id."""
    from core.models import SignalTension, ProjectEdge
    try:
        tensions: dict = {}
        nba = nba or {}
        for dc, nid, n in (db.query(SignalTension.dc_anchor_id, SignalTension.native_id, func.count(SignalTension.id))
                           .filter(SignalTension.project_id == project_id, SignalTension.status == "active")
                           .group_by(SignalTension.dc_anchor_id, SignalTension.native_id).all()):
            # V75-7b: a tension on a native counts for it; one still on an anchor with natives, for each of them
            keys = [f"n:{nid}"] if nid is not None else ([f"n:{x.id}" for x in nba[dc]] if dc in nba else [dc])
            for k in keys:
                tensions[k] = tensions.get(k, 0) + n
        total: dict = {}
        scored: dict = {}
        for src, tgt, impact in (db.query(ProjectEdge.source_id, ProjectEdge.target_id, ProjectEdge.impact)
                                 .filter(ProjectEdge.project_id == project_id).all()):
            for key in {src, tgt}:
                total[key] = total.get(key, 0) + 1
                if impact is not None:
                    scored[key] = scored.get(key, 0) + 1
        return {"tensions": tensions, "edges_total": total, "edges_scored": scored}
    except Exception:
        return None          # mocked or unusual session: fall back to per-DC queries


def _compute_dc_health_score(
    db: Session,
    project_id: int,
    dc_id: str,
    state: dict,
    trends: dict,
    weights: Optional[dict] = None,
    pre: Optional[dict] = None,
    edge_keys: Optional[list] = None,
) -> int:
    """
    Compute a 0–100 health score for a single DC.

    Components (default weights):
      - ppsd_commitment:   40%  — share of the 4 PPSD commitments that are met
      - ppsd_trend:        15%  — direction composite
      - do_cycle:          15%  — progress_pct
      - tensions:          15%  — count of active tensions
      - matrix_coverage:   15%  — % scored cells involving this DC
    """
    from core.models import SignalTension, ProjectEdge

    w = weights or {
        "ppsd_commitment": 40,
        "ppsd_trend": 15,
        "do_cycle": 15,
        "tensions": 15,
        "matrix_coverage": 15,
    }

    scores = {}
    available_weight = 0

    # 1. PPSD commitment — average over the 4 dimensions, counted once at least one is assessed
    ppsd = state.get("ppsd", {})
    ppsd_dims = [v for k, v in ppsd.items() if k in ("people", "process", "system", "data")]
    ppsd_assessed = any(v in _ASSESSED for v in ppsd_dims)
    if ppsd_assessed:
        scores["ppsd_commitment"] = sum(_COMMITMENT_SCORE.get(v, 0) for v in ppsd_dims) / len(ppsd_dims)
        available_weight += w["ppsd_commitment"]

    # 2. PPSD trend
    trend_vals = [v for v in trends.values() if v not in ("unknown",)]
    if trend_vals:
        up_count = sum(1 for v in trend_vals if v == "up")
        down_count = sum(1 for v in trend_vals if v == "down")
        n = len(trend_vals)
        if all(v == "up" for v in trend_vals):
            scores["ppsd_trend"] = 100
        elif all(v == "down" for v in trend_vals):
            scores["ppsd_trend"] = 0
        elif down_count == 0:
            scores["ppsd_trend"] = 60 + (up_count / n) * 40
        elif up_count == 0:
            scores["ppsd_trend"] = 60 - (down_count / n) * 60
        else:
            scores["ppsd_trend"] = 40
        available_weight += w["ppsd_trend"]

    # 3. DO Cycle progress
    do_cycle = state.get("do_cycle", {})
    progress = do_cycle.get("progress_pct", 0)
    if do_cycle.get("state") != "not_started" or progress > 0:
        scores["do_cycle"] = progress
        available_weight += w["do_cycle"]

    # 4. Tensions
    if pre is not None:
        tension_count = pre["tensions"].get(dc_id, 0)
    else:
        tension_count = (
            db.query(func.count(SignalTension.id))
            .filter(
                SignalTension.project_id == project_id,
                SignalTension.dc_anchor_id == dc_id,
                SignalTension.status == "active",
            )
            .scalar()
        ) or 0

    # Tensions: only a positive signal for DCs whose commitments are assessed. When none is,
    # "no tensions" is not informative and the component is left out.
    _tensions_score = max(0, 100 - tension_count * 40)  # 0t→100, 1t→60, 2t→20, 3+→0
    if ppsd_assessed or tension_count > 0:
        scores["tensions"] = _tensions_score
        available_weight += w["tensions"]

    # 5. Matrix coverage — cells involving this DC
    if pre is not None:          # a native reads its anchors' matrix cells (V75-7b)
        dc_edges_total, dc_edges_scored = _edge_counts(pre, edge_keys, dc_id)
    else:
        dc_edges_total = (
            db.query(func.count(ProjectEdge.id))
            .filter(
                ProjectEdge.project_id == project_id,
                (ProjectEdge.source_id == dc_id) | (ProjectEdge.target_id == dc_id),
            )
            .scalar()
        ) or 0
        dc_edges_scored = (
            db.query(func.count(ProjectEdge.id))
            .filter(
                ProjectEdge.project_id == project_id,
                (ProjectEdge.source_id == dc_id) | (ProjectEdge.target_id == dc_id),
                ProjectEdge.impact.isnot(None),
            )
            .scalar()
        ) or 0 if dc_edges_total > 0 else 0

    if dc_edges_total > 0:
        scores["matrix_coverage"] = round(dc_edges_scored / dc_edges_total * 100)
        available_weight += w["matrix_coverage"]

    # Weighted average — redistribute missing component weights proportionally
    if available_weight == 0:
        return 0

    weighted_sum = sum(
        scores[comp] * w[comp]
        for comp in scores
    )
    return round(weighted_sum / available_weight)


def _edge_counts(pre: dict, keys: Optional[list], dc_id: str) -> tuple:
    """(cells, scored cells) of the matrix involving these node ids (the DC's own id by default)."""
    keys = keys or [dc_id]
    return (sum(pre["edges_total"].get(k, 0) for k in keys), sum(pre["edges_scored"].get(k, 0) for k in keys))


def native_health_by_anchor(db: Session, *, project_id: int, dc_anchor_ids: list) -> dict:
    """V75-7b: {anchor id: [{"name", "score"}]} for the anchors that have natives — an anchor with natives has no
    health of its own (per native, no aggregate). Weakest native first."""
    unit_list, nba = _portfolio_units(db, project_id, dc_anchor_ids)
    natives = [u for u in unit_list if u["kind"] == "native"]
    if not natives:
        return {}
    states, trends = _unit_states_and_trends(db, project_id, natives)
    pre = _health_precompute(db, project_id, nba)
    out: dict = {}
    for u in natives:
        score = _compute_dc_health_score(db, project_id, u["key"], states.get(u["key"], {}), trends.get(u["key"], {}),
                                         pre=pre, edge_keys=u["anchor_ids"])
        for a in u["anchor_ids"]:
            out.setdefault(a, []).append({"name": u["label"], "score": score})
    for rows in out.values():
        rows.sort(key=lambda r: (r["score"], r["name"]))
    return out


# ── FR-04-01 batch variant ────────────────────────────────────────────────────

def compute_dc_health_scores_batch(
    db: Session,
    *,
    project_id: int,
    dc_anchor_ids: list,
    weights: Optional[dict] = None,
) -> dict:
    """
    Compute health scores for multiple DCs. Returns {dc_id: int}.
    Used by DC Dashboard index and ExCom summary.
    """
    if not dc_anchor_ids:
        return {}

    states = get_dc_states_batch(db, project_id=project_id, dc_anchor_ids=dc_anchor_ids)
    trends = get_ppsd_trends_batch(db, project_id=project_id, dc_anchor_ids=dc_anchor_ids)

    pre = _health_precompute(db, project_id)
    result = {}
    for dc_id in dc_anchor_ids:
        state = states.get(dc_id, {})
        trend = trends.get(dc_id, {})
        result[dc_id] = _compute_dc_health_score(
            db, project_id, dc_id, state, trend, weights, pre=pre,
        )
    return result


# ── Inter-cycle comparison ────────────────────────────────────────────────────

def _build_inter_cycle_comparison(
    db: Session,
    *,
    project_id: int,
    current_run,
) -> dict:
    """
    Compare current state vs last closed CollectionRun.
    Returns movements list + delta counts.
    """
    from core.models import CollectionRun, DCStateHistory, SignalTension

    closed_runs = (
        db.query(CollectionRun)
        .filter(
            CollectionRun.project_id == project_id,
            CollectionRun.status == "closed",
        )
        .order_by(CollectionRun.closed_at.desc())
        .limit(2)
        .all()
    )

    if not closed_runs:
        return {
            "available": False,
            "previous_run_label": None,
            "movements": ["First cycle — no comparison available."],
            "tensions_resolved": 0,
            "deltas": {},
        }

    prev_run = closed_runs[0]
    prev_label = prev_run.period_label or f"Cycle {prev_run.id}"

    # Count tensions resolved since previous run close
    tensions_resolved = 0
    if prev_run.closed_at:
        tensions_resolved = (
            db.query(func.count(SignalTension.id))
            .filter(
                SignalTension.project_id == project_id,
                SignalTension.status == "resolved",
                SignalTension.resolved_at >= prev_run.closed_at,
            )
            .scalar()
        ) or 0

    # DC state changes since previous run close
    movements = []
    if prev_run.closed_at:
        recent_changes = (
            db.query(DCStateHistory)
            .filter(
                DCStateHistory.project_id == project_id,   # anchors and natives: each its own unit (V75-7)
                DCStateHistory.dimension == "ppsd",
                DCStateHistory.changed_at >= prev_run.closed_at,
            )
            .all()
        )

        improvements = set()
        degradations = set()
        for ch in recent_changes:
            if ch.previous_value not in _ASSESSED or ch.new_value not in _ASSESSED:
                continue          # first assessment, or a journal row from before m094
            _old = _COMMITMENT_SCORE[ch.previous_value]
            _new = _COMMITMENT_SCORE[ch.new_value]
            unit = f"n:{ch.native_id}" if ch.native_id is not None else ch.dc_anchor_id
            if _new > _old:
                improvements.add(unit)
            elif _new < _old:
                degradations.add(unit)

        if improvements:
            movements.append(
                f"{len(improvements)} DC improving since {prev_label}."
            )
        if degradations:
            movements.append(
                f"{len(degradations)} DC degrading since {prev_label}."
            )
        if tensions_resolved:
            movements.append(
                f"{tensions_resolved} tension(s) resolved since {prev_label}."
            )
        if not movements:
            movements.append(f"No significant change since {prev_label}.")

    return {
        "available": True,
        "previous_run_label": prev_label,
        "movements": movements,
        "tensions_resolved": tensions_resolved,
        "deltas": {
            "improvements": len(improvements) if prev_run.closed_at else 0,
            "degradations": len(degradations) if prev_run.closed_at else 0,
        },
    }


# ── Headline / alerts / actions builders ──────────────────────────────────────

def _build_headline(*, improving, degrading, stable, new_assessment,
                    active_tensions, lang="fr") -> str:
    """Build a 1-line summary sentence."""
    parts = []
    if improving:
        parts.append(f"{improving} DC improving")
    if degrading:
        parts.append(f"{degrading} DC degrading")
    if stable:
        parts.append(f"{stable} DC stable")
    if new_assessment:
        parts.append(f"{new_assessment} DC in first assessment")
    if active_tensions:
        parts.append(f"{active_tensions} tension(s) unresolved")

    if not parts:
        return "No data available for summary."

    return ", ".join(parts) + "."


def _build_alerts(*, health_scores, active_tensions, scored_pct,
                  dc_states, lang="fr") -> list:
    """Build attention points list."""
    alerts = []

    # Critical DCs in degradation
    critical = [h for h in health_scores if h["score"] < 40]
    for h in critical[:3]:
        alerts.append(
            f"DC \"{h['dc_label']}\" in critical condition "
            f"(health score: {h['score']}/100)."
        )

    # Old unresolved tensions
    if active_tensions >= 3:
        alerts.append(
            f"{active_tensions} active unresolved tensions — "
            f"risk of contradictory signals."
        )

    # Low matrix coverage
    if scored_pct < 50:
        alerts.append(
            f"Only {scored_pct}% of matrix cells are scored — "
            f"SDRI and ExCom indicators are unreliable."
        )

    # DCs stuck in not_started
    stuck = [
        dc_id for dc_id, s in dc_states.items()
        if s.get("do_cycle", {}).get("state") == "not_started"
    ]
    if len(stuck) > 3:
        alerts.append(
            f"{len(stuck)} DC have not started their DO Cycle."
        )

    return alerts


def _build_next_actions(*, alerts, scored_pct, active_tensions,
                        lang="fr") -> list:
    """Suggest next actions based on alerts."""
    actions = []

    if scored_pct < 60:
        actions.append("Complete matrix scoring to improve SDRI reliability.")
    if active_tensions >= 2:
        actions.append("Resolve active tensions to clarify direction for the affected DCs.")
    if not alerts:
        actions.append("Continue the document analysis cycle in progress.")

    return actions
