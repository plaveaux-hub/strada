"""
packages/decisions/services/portfolio_rebalancing_service.py
─────────────────────────────────────────────────────────────
Module 5.2 — Portfolio Rebalancing

Computes a multi-DC portfolio view combining:
  - DC activation state (active DCs in project)
  - Signal readiness scores (which DCs have high-priority signals)
  - Decision Case coverage (which DCs have open/closed cases)
  - Drift exposure (which DCs have unresolved drift events)
  - Budget & roadmap indicators (from DCStateIndicator)
  - EUF score of the best option per DC (if available)

The result is a ranked portfolio of DCs, each with:
  - A composite Risk-Priority Score (RPS, 0–100)
  - A suggested rebalancing action:
      invest    → high priority, no open case, budget strain
      maintain  → open or executing case, on track
      watch     → signals present, low readiness, no drift
      pause     → executing but severe drift, review recommended
      relaunch  → previously abandoned case with new signals

Public API
----------
  get_portfolio_snapshot(db, project_id)  → dict (JSON-serialisable)
"""

from __future__ import annotations

import logging
from typing import Optional
from sqlalchemy.orm import Session
from sqlalchemy import func

logger = logging.getLogger("strada.decisions.portfolio")


# ── Rebalancing action weights ────────────────────────────────────────────────
# RPS sub-scores: signal readiness, drift, budget/roadmap strain, case gap
_W_SIGNAL   = 0.35   # weight of signal readiness pressure
_W_DRIFT    = 0.30   # weight of unresolved drift
_W_BUDGET   = 0.20   # weight of budget/roadmap strain
_W_CASE_GAP = 0.15   # weight of absence of decision case (opportunity cost)


def _rps(signal_score: float, drift_score: float,
         budget_score: float, case_gap_score: float) -> int:
    """Compute composite Risk-Priority Score 0-100."""
    raw = (
        signal_score  * _W_SIGNAL +
        drift_score   * _W_DRIFT  +
        budget_score  * _W_BUDGET +
        case_gap_score * _W_CASE_GAP
    )
    return min(100, max(0, round(raw)))


def _rebalancing_action(
    rps: int,
    has_active_case: bool,
    has_executing_case: bool,
    has_abandoned_case: bool,
    has_new_signals: bool,
    drift_open: int,
    budget_strain: bool,
) -> str:
    """
    Rule-based rebalancing recommendation.

    Returns one of: invest | maintain | watch | pause | relaunch
    """
    if has_abandoned_case and has_new_signals:
        return "relaunch"
    if has_executing_case and drift_open >= 2:
        return "pause"
    if has_active_case or has_executing_case:
        return "maintain"
    if rps >= 60 or (rps >= 40 and budget_strain):
        return "invest"
    return "watch"


# ── Public API ─────────────────────────────────────────────────────────────────

def get_portfolio_snapshot(db: Session, *, project_id: int) -> dict:
    """
    Build the portfolio snapshot for a project.

    Returns:
    {
      "dcs": [
        {
          "dc_id": str,
          "dc_label": str,
          "rps": int,                        # 0-100 Risk-Priority Score
          "action": str,                     # invest|maintain|watch|pause|relaunch
          "signal_readiness_max": int,       # highest readiness score among signals
          "signal_count_validated": int,
          "case_count_active": int,
          "case_count_closed": int,
          "drift_open": int,
          "budget_strain": bool,
          "roadmap_strain": bool,
          "best_option_usability": float|None,
          "best_option_feasibility": float|None,
        },
        ...
      ],
      "summary": {
        "total_dcs": int,
        "invest_count": int,
        "maintain_count": int,
        "watch_count": int,
        "pause_count": int,
        "relaunch_count": int,
        "high_rps_count": int,   # RPS >= 70
      }
    }
    """
    from core.models import (
        DOMActivation, DOMNode,
        Signal, DecisionCase, DriftEvent,
        DCStateIndicator, DecisionOption,
    )
    from packages.decisions.services.signal_scoring_service import (
        score_all_validated,
    )

    # ── Active DCs ────────────────────────────────────────────────────────────
    activations = (
        db.query(DOMActivation)
        .filter(DOMActivation.project_id == project_id, DOMActivation.active == True)
        .all()
    )
    if not activations:
        return {"dcs": [], "summary": {
            "total_dcs": 0, "invest_count": 0, "maintain_count": 0,
            "watch_count": 0, "pause_count": 0, "relaunch_count": 0,
            "high_rps_count": 0,
        }}

    dc_ids = [a.dom_node_id for a in activations]
    nodes = db.query(DOMNode).filter(DOMNode.id.in_(dc_ids)).all()
    dc_label_map = {n.id: (n.label_en or n.id) for n in nodes}

    # ── Signal readiness index per DC ─────────────────────────────────────────
    try:
        all_scores = score_all_validated(db, project_id)
    except Exception:
        all_scores = []

    # max readiness score per dc_anchor_id
    readiness_by_dc: dict[str, int] = {}
    for r in all_scores:
        if r.dc_anchor_id:
            readiness_by_dc[r.dc_anchor_id] = max(
                readiness_by_dc.get(r.dc_anchor_id, 0), r.score
            )

    # validated signal count per DC
    sig_counts: dict = {}
    for row in (
        db.query(Signal.dc_anchor_id, func.count(Signal.id))
        .filter(
            Signal.project_id == project_id,
            Signal.status == "validated",
            Signal.dc_anchor_id.in_(dc_ids),
            Signal.temporal_status != "superseded",
        )
        .group_by(Signal.dc_anchor_id)
        .all()
    ):
        sig_counts[row[0]] = row[1]

    # proposed signal count per DC (for relaunch detection)
    proposed_by_dc: dict = {}
    for row in (
        db.query(Signal.dc_anchor_id, func.count(Signal.id))
        .filter(
            Signal.project_id == project_id,
            Signal.status == "proposed",
            Signal.dc_anchor_id.in_(dc_ids),
            Signal.temporal_status != "superseded",
        )
        .group_by(Signal.dc_anchor_id)
        .all()
    ):
        proposed_by_dc[row[0]] = row[1]

    # ── Decision Cases per DC ─────────────────────────────────────────────────
    all_cases = (
        db.query(DecisionCase)
        .filter(DecisionCase.project_id == project_id)
        .all()
    )

    # Map by dc_anchor (via signal_id → signal.dc_anchor_id)
    # or directly via DecisionCase.dc_anchor_id if it exists
    active_cases_by_dc:    dict[str, int] = {}
    executing_cases_by_dc: dict[str, int] = {}
    closed_cases_by_dc:    dict[str, int] = {}
    abandoned_cases_by_dc: dict[str, int] = {}
    case_ids_by_dc:        dict[str, list] = {}

    for case in all_cases:
        # Try to resolve DC anchor via signal
        dc_id = None
        if hasattr(case, "dc_anchor_id") and case.dc_anchor_id:
            dc_id = case.dc_anchor_id
        elif case.signal_id:
            sig = db.query(Signal).filter(Signal.id == case.signal_id).first()
            if sig:
                dc_id = sig.dc_anchor_id

        if not dc_id or dc_id not in dc_ids:
            continue

        case_ids_by_dc.setdefault(dc_id, []).append(case.id)

        if case.status in ("draft", "qualified", "options_ready", "executing", "monitoring"):
            active_cases_by_dc[dc_id] = active_cases_by_dc.get(dc_id, 0) + 1
        if case.status in ("executing", "monitoring"):
            executing_cases_by_dc[dc_id] = executing_cases_by_dc.get(dc_id, 0) + 1
        if case.status in ("validated", "closed"):
            closed_cases_by_dc[dc_id] = closed_cases_by_dc.get(dc_id, 0) + 1
        if case.status == "abandoned":
            abandoned_cases_by_dc[dc_id] = abandoned_cases_by_dc.get(dc_id, 0) + 1

    # ── Drift per DC ──────────────────────────────────────────────────────────
    all_case_ids = [c.id for c in all_cases]
    drift_by_case: dict[int, int] = {}
    if all_case_ids:
        for row in (
            db.query(DriftEvent.case_id, func.count(DriftEvent.id))
            .filter(
                DriftEvent.case_id.in_(all_case_ids),
                DriftEvent.status.in_(["detected", "assessed"]),
            )
            .group_by(DriftEvent.case_id)
            .all()
        ):
            drift_by_case[row[0]] = row[1]

    drift_open_by_dc: dict[str, int] = {}
    for dc_id, cids in case_ids_by_dc.items():
        drift_open_by_dc[dc_id] = sum(drift_by_case.get(cid, 0) for cid in cids)

    # ── Budget & roadmap strain ───────────────────────────────────────────────
    _DEGRADED = {"unfunded", "partial", "delayed", "on_hold"}
    budget_strain_by_dc:  dict[str, bool] = {}
    roadmap_strain_by_dc: dict[str, bool] = {}

    indicators = (
        db.query(DCStateIndicator)
        .filter(
            DCStateIndicator.project_id == project_id,
            DCStateIndicator.dc_anchor_id.in_(dc_ids),
            DCStateIndicator.dimension.in_(["budget", "roadmap"]),
        )
        .all()
    )
    for ind in indicators:
        if ind.current_value in _DEGRADED:
            if ind.dimension == "budget":
                budget_strain_by_dc[ind.dc_anchor_id] = True
            else:
                roadmap_strain_by_dc[ind.dc_anchor_id] = True

    # ── Best option EUF scores per DC ────────────────────────────────────────
    best_u_by_dc: dict[str, Optional[float]] = {}
    best_f_by_dc: dict[str, Optional[float]] = {}
    for dc_id, cids in case_ids_by_dc.items():
        if not cids:
            continue
        opts = (
            db.query(DecisionOption)
            .filter(
                DecisionOption.case_id.in_(cids),
                DecisionOption.status.notin_(["rejected", "no_option"]),
            )
            .all()
        )
        if not opts:
            continue
        us, fs = [], []
        for o in opts:
            if o.usability and o.usability.total_score is not None:
                us.append(float(o.usability.total_score))
            if o.feasibility and o.feasibility.total_score is not None:
                fs.append(float(o.feasibility.total_score))
        best_u_by_dc[dc_id] = round(max(us), 3) if us else None
        best_f_by_dc[dc_id] = round(max(fs), 3) if fs else None

    # ── Assemble per-DC rows ──────────────────────────────────────────────────
    dcs = []
    action_counts: dict[str, int] = {"invest": 0, "maintain": 0, "watch": 0,
                                      "pause": 0, "relaunch": 0}

    for dc_id in dc_ids:
        readiness_max  = readiness_by_dc.get(dc_id, 0)
        drift_open     = drift_open_by_dc.get(dc_id, 0)
        budget_strain  = budget_strain_by_dc.get(dc_id, False)
        roadmap_strain = roadmap_strain_by_dc.get(dc_id, False)
        has_active     = active_cases_by_dc.get(dc_id, 0) > 0
        has_executing  = executing_cases_by_dc.get(dc_id, 0) > 0
        has_abandoned  = abandoned_cases_by_dc.get(dc_id, 0) > 0
        has_new_signals = (proposed_by_dc.get(dc_id, 0) > 0 or
                           sig_counts.get(dc_id, 0) > 0)

        # Sub-scores (0-100)
        sig_sub    = min(100, readiness_max)
        drift_sub  = min(100, drift_open * 40)
        budget_sub = 70 if (budget_strain or roadmap_strain) else 0
        case_gap   = 0 if has_active else min(100, readiness_max * 0.6)

        rps_val = _rps(sig_sub, drift_sub, budget_sub, case_gap)
        action  = _rebalancing_action(
            rps_val, has_active, has_executing, has_abandoned,
            has_new_signals, drift_open, budget_strain,
        )
        action_counts[action] = action_counts.get(action, 0) + 1

        dcs.append({
            "dc_id":                   dc_id,
            "dc_label":                dc_label_map.get(dc_id, dc_id),
            "rps":                     rps_val,
            "action":                  action,
            "signal_readiness_max":    readiness_max,
            "signal_count_validated":  sig_counts.get(dc_id, 0),
            "case_count_active":       active_cases_by_dc.get(dc_id, 0),
            "case_count_closed":       closed_cases_by_dc.get(dc_id, 0),
            "drift_open":              drift_open,
            "budget_strain":           budget_strain,
            "roadmap_strain":          roadmap_strain,
            "best_option_usability":   best_u_by_dc.get(dc_id),
            "best_option_feasibility": best_f_by_dc.get(dc_id),
        })

    # Sort by RPS desc, then by action priority
    _action_order = {"pause": 0, "invest": 1, "relaunch": 2,
                     "maintain": 3, "watch": 4}
    dcs.sort(key=lambda d: (-d["rps"], _action_order.get(d["action"], 9)))

    return {
        "dcs": dcs,
        "summary": {
            "total_dcs":     len(dcs),
            "invest_count":  action_counts.get("invest",   0),
            "maintain_count":action_counts.get("maintain", 0),
            "watch_count":   action_counts.get("watch",    0),
            "pause_count":   action_counts.get("pause",    0),
            "relaunch_count":action_counts.get("relaunch", 0),
            "high_rps_count":sum(1 for d in dcs if d["rps"] >= 70),
        },
    }
