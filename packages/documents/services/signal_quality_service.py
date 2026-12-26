"""
signal_quality_service.py — AI-06: Signal detection quality evaluation.

Computes calibration metrics between AI confidence and analyst decisions.

Core concept:
    - PREDICTED POSITIVE  = AI declared the signal (it always does — every signal is a prediction)
    - TRUE POSITIVE (TP)  = AI proposed → analyst validated
    - FALSE POSITIVE (FP) = AI proposed → analyst rejected
    - TRUE NEGATIVE (TN)  = Low confidence → analyst rejected  (conservative threshold)
    - FALSE NEGATIVE (FN) = Low confidence → analyst validated  (model missed a real signal)

Two thresholds:
    Precision mode  : high confidence only = positive prediction
    Coverage mode   : high + medium = positive prediction

All metrics computed from Signal table — no new tables, no migration.
"""

from __future__ import annotations

import logging
from typing import Optional
from sqlalchemy.orm import Session

logger = logging.getLogger("strada.signal_quality")

# ── Constants ─────────────────────────────────────────────────────────────────

VALIDATED_STATUSES = {"validated"}
REJECTED_STATUSES  = {"rejected"}
DECIDED_STATUSES   = {"validated", "rejected"}  # excludes pending/deferred/needs_review

PPSD_DIMENSIONS  = ["people", "process", "system", "data", "budget", "roadmap"]
SIGNAL_CLASSES   = ["contextual", "operational", "decision", "risk"]
CONFIDENCE_LEVELS = ["high", "medium", "low"]

DOC_TYPE_LABELS = {
    "annual_report":         "Annual Report",
    "executive_committee":   "Executive Committee",
    "strategic_document":    "Strategic Document",
    "financial_statement":   "Financial Statement",
    "performance_report":    "Performance Report",
    "project_charter":       "Project Charter",
    "meeting_minutes":       "Meeting Minutes",
    "internal_communication":"Internal Comms",
    "it_architecture":       "IT Architecture",
    "data_governance":       "Data Governance",
    "other":                 "Other",
}


# ── Core metrics ──────────────────────────────────────────────────────────────

def _safe_div(num: float, den: float, default: float = 0.0) -> float:
    return round(num / den, 4) if den > 0 else default


def _confusion_matrix(signals: list[dict], positive_confidences: set[str]) -> dict:
    """
    Compute confusion matrix for a given set of positive confidence levels.

    A signal is a TRUE POSITIVE if it was high-confidence AND validated.
    We approximate TN/FN by treating low-confidence signals as "negative predictions".

    Returns: {tp, fp, tn, fn, precision, recall, f1, accuracy, support}
    """
    tp = fp = tn = fn = 0

    for s in signals:
        conf    = s.get("ai_confidence", "low") or "low"
        status  = s.get("status", "")
        if status not in DECIDED_STATUSES:
            continue

        predicted_positive = conf in positive_confidences
        actually_positive  = status in VALIDATED_STATUSES

        if predicted_positive and actually_positive:
            tp += 1
        elif predicted_positive and not actually_positive:
            fp += 1
        elif not predicted_positive and actually_positive:
            fn += 1
        else:
            tn += 1

    support   = tp + fp + tn + fn
    precision = _safe_div(tp, tp + fp)
    recall    = _safe_div(tp, tp + fn)
    f1        = _safe_div(2 * precision * recall, precision + recall)
    accuracy  = _safe_div(tp + tn, support)

    return {
        "tp": tp, "fp": fp, "tn": tn, "fn": fn,
        "precision": precision,
        "recall":    recall,
        "f1":        f1,
        "accuracy":  accuracy,
        "support":   support,
    }


def _validation_rates(signals: list[dict], group_key: str, group_values: list[str]) -> list[dict]:
    """
    For each group value, compute validation/rejection/pending counts and rates.
    """
    buckets: dict[str, dict] = {v: {"validated": 0, "rejected": 0, "pending": 0, "total": 0} for v in group_values}
    other = {"validated": 0, "rejected": 0, "pending": 0, "total": 0}

    for s in signals:
        key    = (s.get(group_key) or "other").lower()
        status = s.get("status", "")
        target = buckets.get(key, other)
        target["total"] += 1
        if status in VALIDATED_STATUSES:
            target["validated"] += 1
        elif status in REJECTED_STATUSES:
            target["rejected"] += 1
        else:
            target["pending"] += 1

    result = []
    for v in group_values:
        b   = buckets[v]
        tot = b["total"]
        decided = b["validated"] + b["rejected"]
        result.append({
            "key":             v,
            "total":           tot,
            "validated":       b["validated"],
            "rejected":        b["rejected"],
            "pending":         b["pending"],
            "validation_rate": _safe_div(b["validated"], decided),
            "rejection_rate":  _safe_div(b["rejected"],  decided),
        })

    return result


def _temporal_trend(signals: list[dict]) -> list[dict]:
    """
    Validation rate per collection_run_id (chronological).
    """
    from collections import defaultdict
    runs: dict = defaultdict(lambda: {"validated": 0, "rejected": 0, "total": 0, "label": ""})

    for s in signals:
        run_id = s.get("collection_run_id") or 0
        status = s.get("status", "")
        runs[run_id]["total"] += 1
        runs[run_id]["label"] = s.get("period_label") or f"Run #{run_id}"
        if status in VALIDATED_STATUSES:
            runs[run_id]["validated"] += 1
        elif status in REJECTED_STATUSES:
            runs[run_id]["rejected"] += 1

    result = []
    for run_id in sorted(runs.keys()):
        r       = runs[run_id]
        decided = r["validated"] + r["rejected"]
        result.append({
            "run_id":          run_id,
            "label":           r["label"],
            "total":           r["total"],
            "validated":       r["validated"],
            "rejected":        r["rejected"],
            "validation_rate": _safe_div(r["validated"], decided),
        })
    return result


def _auto_recommendations(
    precision_metrics: dict,
    coverage_metrics: dict,
    by_dimension: list[dict],
    by_class: list[dict],
    by_doc_type: list[dict],
) -> list[dict]:
    """
    Rule-based recommendations for prompt calibration.
    Returns list of {severity, category, message, action}.
    """
    recs = []

    # Overall calibration
    prec_p = precision_metrics.get("precision", 0)
    rec_p  = precision_metrics.get("recall",    0)
    f1_p   = precision_metrics.get("f1",        0)

    if prec_p < 0.55:
        recs.append({
            "severity": "high",
            "category": "Calibration",
            "message":  f"High-confidence signals are validated only {prec_p:.0%} of the time — "
                        f"the model is over-confident.",
            "action":   "Tighten the MANDATORY REJECTION GATE in NODE_DETECTION_PROMPT. "
                        "Consider raising the evidence threshold for 'high' confidence declarations.",
        })
    elif prec_p > 0.90 and rec_p < 0.50:
        recs.append({
            "severity": "medium",
            "category": "Calibration",
            "message":  f"Precision is excellent ({prec_p:.0%}) but recall is low ({rec_p:.0%}) — "
                        f"the model misses valid signals.",
            "action":   "Review rejected signals with medium/low confidence. "
                        "Consider expanding the 'medium' confidence criteria in the prompt.",
        })

    # Precision vs Coverage gap
    prec_cov = coverage_metrics.get("precision", 0)
    if prec_p - prec_cov > 0.20:
        recs.append({
            "severity": "medium",
            "category": "Threshold",
            "message":  f"Large gap between Precision mode ({prec_p:.0%}) and Coverage mode ({prec_cov:.0%}) — "
                        f"'medium' confidence signals are mostly rejected.",
            "action":   "The model's 'medium' confidence is poorly calibrated. "
                        "Review prompt guidance on when to declare medium vs low.",
        })

    # Dimension-level issues
    for dim in by_dimension:
        vr = dim.get("validation_rate", 1.0)
        if dim["total"] >= 5 and vr < 0.40:
            recs.append({
                "severity": "high",
                "category": f"Dimension — {dim['key'].capitalize()}",
                "message":  f"Only {vr:.0%} of '{dim['key']}' signals are validated — "
                            f"high false positive rate on this dimension.",
                "action":   f"Strengthen the dimension-specific rejection rule for '{dim['key']}' "
                            f"in Step 2 of the MANDATORY REJECTION GATE.",
            })

    # Signal class issues
    for sc in by_class:
        vr = sc.get("validation_rate", 1.0)
        if sc["total"] >= 5 and vr < 0.30:
            recs.append({
                "severity": "medium",
                "category": f"Signal class — {sc['key']}",
                "message":  f"'{sc['key']}' signals are validated only {vr:.0%} of the time.",
                "action":   f"Review the '{sc['key']}' signal_class definition in the prompt. "
                            f"Consider tightening the criteria or merging with another class.",
            })

    # Doc type issues
    for dt in by_doc_type:
        vr = dt.get("validation_rate", 1.0)
        if dt["total"] >= 5 and vr < 0.35:
            label = DOC_TYPE_LABELS.get(dt["key"], dt["key"])
            recs.append({
                "severity": "medium",
                "category": f"Document type — {label}",
                "message":  f"'{label}' documents produce signals validated only {vr:.0%} of the time.",
                "action":   f"Consider adding a document-type-specific rejection rule for '{label}' "
                            f"or adjusting the maturity_relevance threshold for this type.",
            })

    # No data
    if precision_metrics.get("support", 0) < 20:
        recs.insert(0, {
            "severity": "info",
            "category": "Data volume",
            "message":  "Fewer than 20 decided signals — metrics may not be statistically significant.",
            "action":   "Validate or reject more signals before drawing calibration conclusions.",
        })

    return recs


# ── Public API ────────────────────────────────────────────────────────────────

def get_signal_quality_metrics(
    db: Session,
    *,
    project_id: int,
    collection_run_id: Optional[int] = None,
) -> dict:
    """
    Compute all signal quality metrics for a project.

    Returns a structured dict ready for JSON serialisation and Chart.js rendering.
    Computation is pure Python over a single DB query result — no heavy SQL.
    """
    from core.models import Signal, AnalysisRun

    # ── Fetch signals ─────────────────────────────────────────────────────────
    q = (
        db.query(
            Signal.id,
            Signal.ai_confidence,
            Signal.status,
            Signal.ppsd_dimension,
            Signal.signal_class,
            Signal.assertion_type,
            Signal.collection_run_id,
            Signal.period_label,
            Signal.discount_factor,
            Signal.temporal_status,
            AnalysisRun.id.label("run_id"),
        )
        .join(AnalysisRun, Signal.analysis_run_id == AnalysisRun.id)
        .filter(
            Signal.project_id == project_id,
            Signal.temporal_status != "superseded",
        )
    )

    if collection_run_id:
        q = q.filter(Signal.collection_run_id == collection_run_id)

    rows = q.all()
    signals = [
        {
            "id":                r.id,
            "ai_confidence":     r.ai_confidence or "low",
            "status":            r.status or "pending",
            "ppsd_dimension":    r.ppsd_dimension or "other",
            "signal_class":      r.signal_class or "other",
            "assertion_type":    r.assertion_type or "inferential",
            "collection_run_id": r.collection_run_id,
            "period_label":      r.period_label,
            "discount_factor":   float(r.discount_factor or 0.5),
        }
        for r in rows
    ]

    decided = [s for s in signals if s["status"] in DECIDED_STATUSES]

    # ── Confusion matrices ────────────────────────────────────────────────────
    precision_mode = _confusion_matrix(signals, positive_confidences={"high"})
    coverage_mode  = _confusion_matrix(signals, positive_confidences={"high", "medium"})

    # ── Confidence × decision cross-tab (for heatmap) ────────────────────────
    cross_tab = {}
    for conf in CONFIDENCE_LEVELS:
        cross_tab[conf] = {"validated": 0, "rejected": 0, "pending": 0, "total": 0}
    for s in signals:
        conf = s["ai_confidence"]
        if conf not in cross_tab:
            cross_tab[conf] = {"validated": 0, "rejected": 0, "pending": 0, "total": 0}
        cross_tab[conf]["total"] += 1
        cross_tab[conf][s["status"] if s["status"] in ("validated", "rejected") else "pending"] += 1

    # ── Breakdowns ────────────────────────────────────────────────────────────
    by_dimension = _validation_rates(signals, "ppsd_dimension", PPSD_DIMENSIONS)
    by_class     = _validation_rates(signals, "signal_class",   SIGNAL_CLASSES)
    by_assertion = _validation_rates(signals, "assertion_type", ["declarative", "inferential"])
    temporal     = _temporal_trend(signals)

    # ── Recommendations ───────────────────────────────────────────────────────
    recommendations = _auto_recommendations(
        precision_mode, coverage_mode, by_dimension, by_class, []
    )

    # ── Summary stats ─────────────────────────────────────────────────────────
    total       = len(signals)
    n_validated = sum(1 for s in signals if s["status"] in VALIDATED_STATUSES)
    n_rejected  = sum(1 for s in signals if s["status"] in REJECTED_STATUSES)
    n_pending   = total - len(decided)
    overall_vr  = _safe_div(n_validated, len(decided))

    return {
        "summary": {
            "total_signals":    total,
            "decided":          len(decided),
            "validated":        n_validated,
            "rejected":         n_rejected,
            "pending":          n_pending,
            "overall_validation_rate": overall_vr,
        },
        "precision_mode":  precision_mode,
        "coverage_mode":   coverage_mode,
        "cross_tab":       cross_tab,
        "by_dimension":    by_dimension,
        "by_class":        by_class,
        "by_assertion":    by_assertion,
        "temporal":        temporal,
        "recommendations": recommendations,
        "filters": {
            "project_id":        project_id,
            "collection_run_id": collection_run_id,
        },
    }
