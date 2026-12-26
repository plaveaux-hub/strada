"""
packages/decisions/services/signal_calibration_service.py
─────────────────────────────────────────────────────────
R-CAL-2 — Signal Scoring Feedback Loop

Logs analyst decisions on signals and computes precision/recall metrics
per score bucket, enabling empirical recalibration of scoring thresholds.

Public API
----------
  log_decision(db, signal_id, project_id, decision, *, decided_by,
               rejection_reason, readiness_score, contributions)
      → int (log entry id)

  get_calibration_report(db, project_id, *, days_back)
      → CalibrationReport

  get_recalibration_recommendations(report)
      → list[dict]
"""

from __future__ import annotations
from core.timeutil import utcnow

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import text
from sqlalchemy.orm import Session

logger = logging.getLogger("strada.decisions.calibration")

# ── Precision target ──────────────────────────────────────────────────────────
_TARGET_PRECISION_ALERT   = 0.70   # >= 70% of alert-bucket signals should be validated
_TARGET_PRECISION_SUGGEST = 0.50   # >= 50% of suggest-bucket signals should be validated
_MIN_SAMPLE               = 5      # ignore bucket with fewer decided signals


# ══════════════════════════════════════════════════════════════════════════════
# Data structures
# ══════════════════════════════════════════════════════════════════════════════

@dataclass
class BucketStats:
    bucket:        str          # 'alert' | 'suggest' | 'low'
    total:         int = 0
    validated:     int = 0
    rejected:      int = 0
    deferred:      int = 0
    reformulated:  int = 0

    @property
    def decided(self) -> int:
        return self.validated + self.rejected

    @property
    def precision(self) -> Optional[float]:
        """Validated / (validated + rejected). None when sample too small."""
        if self.decided < _MIN_SAMPLE:
            return None
        return round(self.validated / self.decided, 3)

    @property
    def rejection_rate(self) -> Optional[float]:
        if self.decided < _MIN_SAMPLE:
            return None
        return round(self.rejected / self.decided, 3)

    def to_dict(self) -> dict:
        return {
            "bucket":       self.bucket,
            "total":        self.total,
            "validated":    self.validated,
            "rejected":     self.rejected,
            "deferred":     self.deferred,
            "reformulated": self.reformulated,
            "decided":      self.decided,
            "precision":    self.precision,
            "rejection_rate": self.rejection_rate,
        }


@dataclass
class RejectionBreakdown:
    """Most frequent rejection reasons per bucket."""
    bucket:  str
    reasons: dict[str, int] = field(default_factory=dict)   # {reason: count}


@dataclass
class CalibrationReport:
    project_id:   int
    days_back:    int
    generated_at: datetime
    buckets:      dict[str, BucketStats]   # keyed by bucket name
    by_dimension: list[dict]               # per PPSD dimension
    by_class:     list[dict]               # per signal_class
    rejections:   list[RejectionBreakdown]
    total_logged: int

    def to_dict(self) -> dict:
        return {
            "project_id":   self.project_id,
            "days_back":    self.days_back,
            "generated_at": self.generated_at.isoformat(),
            "buckets":      {k: v.to_dict() for k, v in self.buckets.items()},
            "by_dimension": self.by_dimension,
            "by_class":     self.by_class,
            "rejections":   [
                {"bucket": r.bucket, "reasons": r.reasons}
                for r in self.rejections
            ],
            "total_logged": self.total_logged,
        }


# ══════════════════════════════════════════════════════════════════════════════
# Log writer
# ══════════════════════════════════════════════════════════════════════════════

def log_decision(
    db: Session,
    signal_id: int,
    project_id: int,
    decision: str,          # validated | rejected | deferred | reformulated
    *,
    decided_by: Optional[int] = None,
    rejection_reason: Optional[str] = None,
    readiness_score: Optional[int] = None,
    contributions: Optional[dict] = None,
) -> int:
    """
    Write a calibration log entry for an analyst decision on a signal.

    Should be called after persisting the new signal status — e.g. from the
    signal validation API route, right after db.commit().

    Returns the new log entry id, or -1 on failure (non-blocking).
    """
    try:
        from core.models import Signal
        sig = db.query(Signal).filter(
            Signal.id == signal_id,
            Signal.project_id == project_id,
        ).first()
        if not sig:
            return -1

        # Compute readiness score if not provided
        if readiness_score is None:
            try:
                from packages.decisions.services.signal_scoring_service import score_signal
                result = score_signal(db, signal_id, project_id)
                readiness_score = result.score
                contributions   = result.contributions
                bucket          = result.level
            except Exception:
                readiness_score = 0
                bucket          = "low"
        else:
            from packages.decisions.services.signal_scoring_service import (
                SCORE_ALERT, SCORE_SUGGEST,
            )
            if readiness_score >= SCORE_ALERT:
                bucket = "alert"
            elif readiness_score >= SCORE_SUGGEST:
                bucket = "suggest"
            else:
                bucket = "low"

        row = db.execute(text("""
            INSERT INTO signal_calibration_log (
                signal_id, project_id, analysis_run_id,
                readiness_score, score_bucket, score_contributions,
                decision, rejection_reason,
                decided_by, decided_at,
                dc_anchor_id, ppsd_dimension, intensity,
                direction, motivation, ai_confidence, signal_class,
                tenant_id
            ) VALUES (
                :signal_id, :project_id, :analysis_run_id,
                :readiness_score, :score_bucket, :score_contributions,
                :decision, :rejection_reason,
                :decided_by, :decided_at,
                :dc_anchor_id, :ppsd_dimension, :intensity,
                :direction, :motivation, :ai_confidence, :signal_class,
                :tenant_id
            )
        """), {
            "signal_id":          signal_id,
            "project_id":         project_id,
            "analysis_run_id":    sig.analysis_run_id,
            "readiness_score":    readiness_score,
            "score_bucket":       bucket,
            "score_contributions": json.dumps(contributions or {}),
            "decision":           decision,
            "rejection_reason":   rejection_reason,
            "decided_by":         decided_by,
            "decided_at":         utcnow().isoformat(),
            "dc_anchor_id":       sig.dc_anchor_id,
            "ppsd_dimension":     sig.ppsd_dimension,
            "intensity":          sig.intensity,
            "direction":          sig.direction,
            "motivation":         sig.motivation,
            "ai_confidence":      sig.ai_confidence,
            "signal_class":       sig.signal_class,
            "tenant_id":          "default",
        })
        db.commit()
        return row.lastrowid or -1

    except Exception as exc:
        logger.warning("log_decision: signal %d: %s", signal_id, exc)
        return -1


# ══════════════════════════════════════════════════════════════════════════════
# Report builder
# ══════════════════════════════════════════════════════════════════════════════

def get_calibration_report(
    db: Session,
    project_id: int,
    *,
    days_back: int = 30,
) -> CalibrationReport:
    """
    Compute the calibration report for a project over the last N days.

    Aggregates signal_calibration_log into:
      - BucketStats per bucket (alert / suggest / low)
      - Breakdown by PPSD dimension
      - Breakdown by signal_class
      - Top rejection reasons per bucket
    """
    since = (utcnow() - timedelta(days=days_back)).isoformat()

    # ── Per-bucket aggregation ────────────────────────────────────────────────
    bucket_rows = db.execute(text("""
        SELECT
            score_bucket,
            decision,
            COUNT(*) as cnt
        FROM signal_calibration_log
        WHERE project_id = :pid
          AND decided_at >= :since
        GROUP BY score_bucket, decision
    """), {"pid": project_id, "since": since}).fetchall()

    buckets: dict[str, BucketStats] = {
        "alert":   BucketStats("alert"),
        "suggest": BucketStats("suggest"),
        "low":     BucketStats("low"),
    }
    total_logged = 0
    for row in bucket_rows:
        b = buckets.get(row[0])
        if b is None:
            continue
        cnt = row[2]
        total_logged += cnt
        b.total += cnt
        if row[1] == "validated":     b.validated    += cnt
        elif row[1] == "rejected":    b.rejected      += cnt
        elif row[1] == "deferred":    b.deferred      += cnt
        elif row[1] == "reformulated":b.reformulated  += cnt

    # ── By PPSD dimension ─────────────────────────────────────────────────────
    dim_rows = db.execute(text("""
        SELECT
            ppsd_dimension,
            decision,
            COUNT(*) as cnt
        FROM signal_calibration_log
        WHERE project_id = :pid
          AND decided_at >= :since
          AND ppsd_dimension IS NOT NULL
        GROUP BY ppsd_dimension, decision
    """), {"pid": project_id, "since": since}).fetchall()

    dim_map: dict[str, dict] = {}
    for row in dim_rows:
        dim = row[0]
        if dim not in dim_map:
            dim_map[dim] = {"key": dim, "validated": 0, "rejected": 0,
                            "deferred": 0, "total": 0}
        dim_map[dim]["total"] += row[2]
        if row[1] in dim_map[dim]:
            dim_map[dim][row[1]] += row[2]

    by_dimension = []
    for d in dim_map.values():
        decided = d["validated"] + d["rejected"]
        d["precision"] = round(d["validated"] / decided, 3) if decided >= _MIN_SAMPLE else None
        by_dimension.append(d)
    by_dimension.sort(key=lambda d: -(d["total"]))

    # ── By signal class ───────────────────────────────────────────────────────
    class_rows = db.execute(text("""
        SELECT
            signal_class,
            decision,
            COUNT(*) as cnt
        FROM signal_calibration_log
        WHERE project_id = :pid
          AND decided_at >= :since
          AND signal_class IS NOT NULL
        GROUP BY signal_class, decision
    """), {"pid": project_id, "since": since}).fetchall()

    class_map: dict[str, dict] = {}
    for row in class_rows:
        cls = row[0]
        if cls not in class_map:
            class_map[cls] = {"key": cls, "validated": 0, "rejected": 0,
                              "deferred": 0, "total": 0}
        class_map[cls]["total"] += row[2]
        if row[1] in class_map[cls]:
            class_map[cls][row[1]] += row[2]

    by_class = []
    for c in class_map.values():
        decided = c["validated"] + c["rejected"]
        c["precision"] = round(c["validated"] / decided, 3) if decided >= _MIN_SAMPLE else None
        by_class.append(c)
    by_class.sort(key=lambda c: -(c["total"]))

    # ── Rejection reasons ─────────────────────────────────────────────────────
    rej_rows = db.execute(text("""
        SELECT score_bucket, rejection_reason, COUNT(*) as cnt
        FROM signal_calibration_log
        WHERE project_id = :pid
          AND decided_at >= :since
          AND decision = 'rejected'
          AND rejection_reason IS NOT NULL
        GROUP BY score_bucket, rejection_reason
        ORDER BY score_bucket, cnt DESC
    """), {"pid": project_id, "since": since}).fetchall()

    rej_map: dict[str, RejectionBreakdown] = {}
    for row in rej_rows:
        b = row[0]
        if b not in rej_map:
            rej_map[b] = RejectionBreakdown(bucket=b)
        rej_map[b].reasons[row[1]] = row[2]

    return CalibrationReport(
        project_id   = project_id,
        days_back    = days_back,
        generated_at = utcnow(),
        buckets      = buckets,
        by_dimension = by_dimension,
        by_class     = by_class,
        rejections   = list(rej_map.values()),
        total_logged = total_logged,
    )


# ══════════════════════════════════════════════════════════════════════════════
# Recommendations
# ══════════════════════════════════════════════════════════════════════════════

def get_recalibration_recommendations(report: CalibrationReport) -> list[dict]:
    """
    Derive threshold adjustment recommendations from a CalibrationReport.

    Returns list of dicts with: severity, category, message, action.

    Rules:
      - alert bucket precision < 70% → recommend raising threshold_alert
      - suggest bucket precision < 50% → recommend raising threshold_suggest
      - low bucket has many validated → recommend lowering threshold_suggest
      - a single rejection reason > 50% → identify systematic false-positive
    """
    recs = []
    alert   = report.buckets.get("alert")
    suggest = report.buckets.get("suggest")
    low     = report.buckets.get("low")

    # Alert bucket under-performing
    if alert and alert.precision is not None and alert.precision < _TARGET_PRECISION_ALERT:
        pct = round(alert.precision * 100)
        recs.append({
            "severity": "high",
            "category": "threshold_alert",
            "message": (
                f"Alert bucket precision is {pct}% "
                f"(target ≥ {round(_TARGET_PRECISION_ALERT*100)}%). "
                f"{alert.rejected} of {alert.decided} alerted signals were rejected."
            ),
            "action": (
                "Consider raising threshold_alert from its current value (+5 to +10). "
                "Set via Admin → Settings → AppSettings → dom_dl.signal_scoring.threshold_alert."
            ),
        })

    # Suggest bucket under-performing
    if suggest and suggest.precision is not None and suggest.precision < _TARGET_PRECISION_SUGGEST:
        pct = round(suggest.precision * 100)
        recs.append({
            "severity": "medium",
            "category": "threshold_suggest",
            "message": (
                f"Suggest bucket precision is {pct}% "
                f"(target ≥ {round(_TARGET_PRECISION_SUGGEST*100)}%). "
                f"{suggest.rejected} of {suggest.decided} suggested signals were rejected."
            ),
            "action": (
                "Consider raising threshold_suggest (+5). "
                "Alternatively, improve SKOS mappings to reduce false anchoring."
            ),
        })

    # Low bucket contains validated signals
    if low and low.validated >= _MIN_SAMPLE:
        recs.append({
            "severity": "medium",
            "category": "threshold_suggest",
            "message": (
                f"{low.validated} signals below the suggest threshold were manually validated. "
                "These would be missed by automatic readiness detection."
            ),
            "action": (
                "Consider lowering threshold_suggest (-5 to -10) to surface these signals. "
                "Review weight_intensity_moderate if moderate signals are systematically under-scored."
            ),
        })

    # Systematic rejection reason in alert bucket
    alert_rej = next((r for r in report.rejections if r.bucket == "alert"), None)
    if alert_rej and alert and alert.rejected >= _MIN_SAMPLE:
        top_reason, top_count = max(alert_rej.reasons.items(), key=lambda x: x[1])
        if top_count / alert.rejected >= 0.5:
            recs.append({
                "severity": "medium",
                "category": "systematic_fp",
                "message": (
                    f"'{top_reason}' accounts for {round(top_count/alert.rejected*100)}% "
                    f"of alert-bucket rejections."
                ),
                "action": _rejection_action(top_reason),
            })

    if not recs:
        recs.append({
            "severity": "info",
            "category": "no_action",
            "message": "All precision targets met — no threshold adjustment recommended.",
            "action":  "Continue monitoring. Review again after 30 additional decisions.",
        })

    return recs


def _rejection_action(reason: str) -> str:
    return {
        "false_positive":  "Check weight_intensity_strong — may be over-weighted for the current corpus.",
        "out_of_scope":    "Review DC activation — some DCs may be activated but not relevant to the project scope.",
        "duplicate":       "Enable deduplication post-processing or improve supersedes_signal logic.",
        "misclassified":   "Improve SKOS mappings so passages anchor to the correct DC.",
        "low_evidence":    "confidence_cap_min_chars may be too low — raise it to require longer evidence excerpts.",
        "other":           "Review analyst notes in the calibration log for patterns.",
    }.get(reason, "Review the calibration log for this rejection reason.")
