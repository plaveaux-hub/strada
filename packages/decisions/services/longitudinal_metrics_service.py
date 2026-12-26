"""
packages/decisions/services/longitudinal_metrics_service.py
────────────────────────────────────────────────────────────
WP12 — DOM-DL Longitudinal Quality Metrics

Computes the framework's own performance indicators over time:
  - Case closure rate
  - Validation delay (signal validated → case closed, in days)
  - No-option frequency
  - Re-evaluation rate (drift events per closed case)
  - Projection vs outcome accuracy
  - Distribution by impact level

These metrics make the governance framework itself measurable,
fulfilling the Inter-cycle Learning requirement of DOM-DL §5.

Public API
----------
  get_longitudinal_report(db, project_id)  → dict
"""

from __future__ import annotations
from core.timeutil import utcnow

import logging
from datetime import datetime, timedelta
from sqlalchemy.orm import Session

logger = logging.getLogger("strada.decisions.longitudinal")


def get_longitudinal_report(db: Session, project_id: int) -> dict:
    """
    Compute all DOM-DL longitudinal quality KPIs for a project.

    Returns:
    {
      "ok": bool,
      "as_of": str,                   — ISO timestamp
      "total_cases": int,
      "case_closure_rate": float,     — closed / total
      "avg_validation_delay_days": float | None,
      "no_option_frequency": float,   — no-option / total decided
      "re_evaluation_rate": float,    — avg drift events per closed case
      "by_impact": {                  — distribution by impact level
          "critical": int, "highly_significant": int, ...
      },
      "monthly_trend": [              — last 6 months
          {"month": "2026-01", "cases_opened": int, "cases_closed": int,
           "signals_validated": int}
      ],
      "threshold_history": [          — recent AppSettings changes
          {"key": str, "old": str, "new": str, "changed_at": str, "changed_by": str}
      ],
    }
    """
    from core.models import DecisionCase, Signal, DriftEvent
    from sqlalchemy import func

    now = utcnow()
    as_of = now.isoformat()

    # ── Case overview ─────────────────────────────────────────────────────────
    all_cases = (
        db.query(DecisionCase)
        .filter(DecisionCase.project_id == project_id)
        .all()
    )
    total_cases  = len(all_cases)
    closed_cases = [c for c in all_cases if c.status in ("closed", "validated")]
    open_cases   = [c for c in all_cases if c.status not in ("closed", "validated", "abandoned")]
    abandoned    = [c for c in all_cases if c.status == "abandoned"]

    closure_rate = round(len(closed_cases) / total_cases, 3) if total_cases else None

    # ── Validation delay: signal.reviewed_at → case.closed_at ────────────────
    delays = []
    for case in closed_cases:
        closed_at = getattr(case, "closed_at", None) or getattr(case, "updated_at", None)
        if not closed_at:
            continue
        if case.signal_id:
            try:
                sig = db.query(Signal).filter(Signal.id == case.signal_id).first()
                if sig and sig.reviewed_at and closed_at:
                    ra = sig.reviewed_at
                    ca = closed_at
                    if isinstance(ra, str):
                        ra = datetime.fromisoformat(ra)
                    if isinstance(ca, str):
                        ca = datetime.fromisoformat(ca)
                    if ca > ra:
                        delays.append((ca - ra).days)
            except Exception as _e:
                logger.debug("longitudinal_metrics: delay parse failed (skipped): %s", _e)
    avg_delay = round(sum(delays) / len(delays), 1) if delays else None

    # ── No-option frequency ───────────────────────────────────────────────────
    decided = closed_cases + abandoned
    no_opt  = sum(1 for c in all_cases if getattr(c, "no_option_detected", False))
    no_opt_freq = round(no_opt / len(decided), 3) if decided else None

    # ── Re-evaluation rate (drift per closed case) ────────────────────────────
    if closed_cases:
        closed_ids  = [c.id for c in closed_cases]
        drift_total = (
            db.query(func.count(DriftEvent.id))
            .filter(DriftEvent.case_id.in_(closed_ids))
            .scalar()
        ) or 0
        reeval_rate = round(drift_total / len(closed_cases), 2)
    else:
        reeval_rate = None

    # ── Distribution by impact level ──────────────────────────────────────────
    by_impact: dict[str, int] = {}
    for c in all_cases:
        lvl = getattr(c, "impact_level", None) or "unknown"
        by_impact[lvl] = by_impact.get(lvl, 0) + 1

    # ── Monthly trend (last 6 months) ─────────────────────────────────────────
    monthly_trend = []
    for months_ago in range(5, -1, -1):
        month_start = (now.replace(day=1) - timedelta(days=months_ago * 30)).replace(day=1)
        month_end   = (month_start + timedelta(days=32)).replace(day=1)
        label       = month_start.strftime("%Y-%m")

        # Cases opened in this month
        opened = sum(
            1 for c in all_cases
            if c.created_at and _in_range(c.created_at, month_start, month_end)
        )
        # Cases closed in this month
        closed_mo = sum(
            1 for c in closed_cases
            if _closed_in(c, month_start, month_end)
        )
        # Signals validated in this month
        sigs_val = (
            db.query(func.count(Signal.id))
            .filter(
                Signal.project_id == project_id,
                Signal.status == "validated",
                Signal.reviewed_at >= month_start,      # a datetime: PostgreSQL does not compare timestamp to text
                Signal.reviewed_at < month_end,
            )
            .scalar()
        ) or 0

        monthly_trend.append({
            "month":             label,
            "cases_opened":      opened,
            "cases_closed":      closed_mo,
            "signals_validated": sigs_val,
        })

    # ── Threshold history (last 20 AppSettings changes) ──────────────────────
    threshold_history = _threshold_history(db)

    return {
        "ok":                      True,
        "as_of":                   as_of,
        "total_cases":             total_cases,
        "closed_cases":            len(closed_cases),
        "open_cases":              len(open_cases),
        "abandoned_cases":         len(abandoned),
        "case_closure_rate":       closure_rate,
        "avg_validation_delay_days": avg_delay,
        "no_option_frequency":     no_opt_freq,
        "re_evaluation_rate":      reeval_rate,
        "by_impact":               by_impact,
        "monthly_trend":           monthly_trend,
        "threshold_history":       threshold_history,
    }


def _threshold_history(db: Session) -> list:
    """Last 20 changes of the DOM-DL thresholds (settings log); empty when the log table is missing."""
    try:
        from sqlalchemy import text
        with db.begin_nested():                   # a missing table must not abort the caller's transaction
            rows = db.execute(text("""
                SELECT asl.key, asl.old_value, asl.new_value,
                       asl.changed_at, u.display_name AS changed_by, asl.reason
                FROM appsetting_log asl
                LEFT JOIN users u ON u.id = asl.changed_by
                WHERE asl.key LIKE 'dom_dl.%'
                ORDER BY asl.changed_at DESC
                LIMIT 20
            """)).fetchall()
        return [dict(r._mapping) for r in rows]
    except Exception as e:
        logger.debug("threshold_history: %s", e)
        return []


def _in_range(dt, start: datetime, end: datetime) -> bool:
    if isinstance(dt, str):
        try:
            dt = datetime.fromisoformat(dt)
        except Exception:
            return False
    if dt.tzinfo is not None:
        dt = dt.replace(tzinfo=None)
    return start <= dt < end


def _closed_in(case, start: datetime, end: datetime) -> bool:
    closed_at = getattr(case, "closed_at", None) or getattr(case, "updated_at", None)
    if not closed_at:
        return False
    return _in_range(closed_at, start, end)
