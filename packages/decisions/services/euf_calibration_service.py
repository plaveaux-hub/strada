"""
packages/decisions/services/euf_calibration_service.py
─────────────────────────────────────────────────────────
R-CAL-3 — Empirical EUF Threshold Calibration

Analyses historical Decision Cases to determine what usability and
feasibility threshold values would have correctly classified options
as selected vs not-selected.

Currently the defaults are:
  dom_dl.euf.usability.threshold   = 0.45
  dom_dl.euf.feasibility.threshold = 0.45

These were set by convention. This service computes what the optimal
values would have been given actual validated cases, and generates
recalibration recommendations.

Public API
----------
  get_euf_calibration_report(db, project_id)  → dict
"""

from __future__ import annotations

import logging
from sqlalchemy.orm import Session

logger = logging.getLogger("strada.decisions.euf_calibration")

# Candidate threshold values to evaluate
_THRESHOLD_CANDIDATES = [0.30, 0.35, 0.40, 0.45, 0.50, 0.55, 0.60, 0.65, 0.70]
_MIN_SAMPLE = 5   # minimum options needed for meaningful statistics


def get_euf_calibration_report(db: Session, project_id: int) -> dict:
    """
    Analyse historical options to recommend optimal EUF thresholds.

    For each candidate threshold pair (u_thresh, f_thresh):
      - An option is predicted "viable" if usability >= u_thresh AND feasibility >= f_thresh
      - Ground truth "selected" = the option that was actually chosen (status == 'validated')
      - Compute precision, recall, F1

    The threshold pair maximising F1 on historical data is recommended.

    Returns:
    {
      "ok": bool,
      "total_options": int,
      "selected_options": int,
      "current_thresholds": {"usability": float, "feasibility": float},
      "optimal_thresholds": {"usability": float, "feasibility": float},
      "optimal_f1": float,
      "current_f1": float,
      "improvement": float,
      "all_results": [{"u": float, "f": float, "precision": float, "recall": float, "f1": float}],
      "recommendations": [str],
    }
    """
    from core.models import DecisionOption, DecisionCase

    # Load current thresholds
    try:
        from packages.decisions.services.euf_service import _get_float_setting
        current_u = _get_float_setting(db, "dom_dl.euf.usability.threshold",   0.45)
        current_f = _get_float_setting(db, "dom_dl.euf.feasibility.threshold",  0.45)
    except Exception:
        current_u, current_f = 0.45, 0.45

    # Fetch all options for closed cases in this project
    closed_cases = (
        db.query(DecisionCase.id)
        .filter(
            DecisionCase.project_id == project_id,
            DecisionCase.status.in_(["closed", "validated", "abandoned"]),
        )
        .all()
    )
    case_ids = [r[0] for r in closed_cases]

    if not case_ids:
        return {
            "ok": False,
            "error": "No closed Decision Cases found. Close at least one case to enable calibration.",
        }

    options = (
        db.query(DecisionOption)
        .filter(DecisionOption.case_id.in_(case_ids))
        .all()
    )

    # Filter to options with both scores
    scored = []
    for o in options:
        u = None
        f = None
        try:
            if o.usability and o.usability.total_score is not None:
                u = float(o.usability.total_score)
            if o.feasibility and o.feasibility.total_score is not None:
                f = float(o.feasibility.total_score)
        except Exception as _e:
            logger.debug("euf_calibration: option score read failed (skipped): %s", _e)
        if u is not None and f is not None:
            scored.append({
                "usability":    u,
                "feasibility":  f,
                "selected":     o.status in ("selected", "implemented"),  # analyst-selected option
            })

    if len(scored) < _MIN_SAMPLE:
        return {
            "ok":    False,
            "error": (
                f"Only {len(scored)} scored options found (minimum {_MIN_SAMPLE}). "
                "Score more options to enable calibration."
            ),
        }

    n_selected = sum(1 for o in scored if o["selected"])

    def _metrics(u_thresh: float, f_thresh: float):
        tp = sum(1 for o in scored if o["usability"] >= u_thresh
                 and o["feasibility"] >= f_thresh and o["selected"])
        fp = sum(1 for o in scored if o["usability"] >= u_thresh
                 and o["feasibility"] >= f_thresh and not o["selected"])
        fn = sum(1 for o in scored if (o["usability"] < u_thresh
                 or o["feasibility"] < f_thresh) and o["selected"])
        precision = round(tp / (tp + fp), 3) if (tp + fp) > 0 else 0.0
        recall    = round(tp / (tp + fn), 3) if (tp + fn) > 0 else 0.0
        f1        = round(2 * precision * recall / (precision + recall), 3) if (precision + recall) > 0 else 0.0
        return {"precision": precision, "recall": recall, "f1": f1, "tp": tp, "fp": fp, "fn": fn}

    # Grid search
    all_results = []
    best_f1 = -1.0
    best_u  = current_u
    best_f  = current_f

    for u in _THRESHOLD_CANDIDATES:
        for f in _THRESHOLD_CANDIDATES:
            m = _metrics(u, f)
            all_results.append({"u": u, "f": f, **m})
            if m["f1"] > best_f1:
                best_f1 = m["f1"]
                best_u  = u
                best_f  = f

    current_metrics = _metrics(current_u, current_f)
    current_f1      = current_metrics["f1"]
    improvement     = round(best_f1 - current_f1, 3)

    # Recommendations
    recs = []
    if improvement >= 0.05:
        recs.append(
            f"Raising usability threshold to {best_u} and feasibility to {best_f} "
            f"would improve F1 from {current_f1:.0%} to {best_f1:.0%} "
            f"(+{improvement:.0%}). Update via Admin → Settings → AppSettings."
        )
    elif improvement > 0:
        recs.append(
            f"Marginal improvement possible ({improvement:.1%}). "
            "Current thresholds are near-optimal for this dataset."
        )
    else:
        recs.append(
            "Current thresholds are optimal for the historical data. "
            "No change recommended."
        )

    if current_metrics["recall"] < 0.6:
        recs.append(
            f"Recall is only {current_metrics['recall']:.0%} — many selected options "
            "score below the current threshold. Consider lowering usability or "
            "feasibility thresholds, or reviewing scoring methodology."
        )
    if current_metrics["precision"] < 0.5:
        recs.append(
            f"Precision is only {current_metrics['precision']:.0%} — many "
            "above-threshold options were not selected. Thresholds may be too permissive."
        )

    return {
        "ok":                True,
        "total_options":     len(scored),
        "selected_options":  n_selected,
        "current_thresholds": {"usability": current_u, "feasibility": current_f},
        "current_metrics":   current_metrics,
        "current_f1":        current_f1,
        "optimal_thresholds":{"usability": best_u, "feasibility": best_f},
        "optimal_f1":        best_f1,
        "improvement":       improvement,
        "all_results":       sorted(all_results, key=lambda x: -x["f1"])[:20],
        "recommendations":   recs,
    }
