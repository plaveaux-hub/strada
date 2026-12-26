"""
ai_calibration_service.py — Calibration confiance LLM P1+P2

P1 — Collecte: record_analyst_action() called from accept/skip endpoints
P2 — Calibration: compute_calibration() + apply_calibration()
     - Compute acceptance rate by (matrix_key, ai_confidence)
     - If claimed 'high' confidence has accept rate < 60% → flag as overconfident
     - Recalculate weekly via scheduler

Exposes:
  record_analyst_action(db, *, project_id, matrix_key, source_id, target_id,
                         ai_confidence, proposed_score, analyst_action,
                         analyst_score, analyst_id)

  compute_calibration(db, project_id) → dict
  get_calibration_report(db, project_id) → dict
"""
from __future__ import annotations
from core.timeutil import utcnow

import json
import logging
from datetime import datetime
from typing import Optional

from sqlalchemy import text
from sqlalchemy.orm import Session
from core.ai_json import safe_json_field

logger = logging.getLogger("strada.ai_calibration")

# Thresholds
_HIGH_CONF_MIN_ACCEPT_RATE  = 0.60   # below this → high confidence is overconfident
_MED_CONF_MIN_ACCEPT_RATE   = 0.40
_MIN_SAMPLES_FOR_CALIBRATION = 10    # don't calibrate with fewer samples


def record_analyst_action(
    db: Session,
    *,
    project_id: int,
    matrix_key: str,
    source_id: str,
    target_id: str,
    ai_confidence: str,
    proposed_score: Optional[int],
    analyst_action: str,        # accept | skip | amend
    analyst_score: Optional[int] = None,
    analyst_id: Optional[int]   = None,
) -> None:
    """
    Record one analyst decision on an AI proposal.
    Called from accept_ai_suggestion() and skip_ai_suggestion() routes.
    """
    try:
        db.execute(text("""
            INSERT INTO matrix_ai_calibration_log
            (project_id, matrix_key, source_id, target_id, ai_confidence,
             proposed_score, analyst_action, analyst_score, analyst_id, recorded_at)
            VALUES (:pid, :mkey, :src, :tgt, :conf,
                    :pscore, :action, :ascore, :uid, :now)
        """), {
            "pid":    project_id,
            "mkey":   matrix_key,
            "src":    str(source_id),
            "tgt":    str(target_id),
            "conf":   ai_confidence or "medium",
            "pscore": proposed_score,
            "action": analyst_action,
            "ascore": analyst_score,
            "uid":    analyst_id,
            "now":    utcnow(),
        })
        db.flush()
    except Exception as e:
        logger.warning("ai_calibration: record failed: %s", e)


def compute_calibration(db: Session, project_id: int) -> dict:
    """
    Compute acceptance rates per (matrix_key, ai_confidence).
    Returns calibration dict with flags for overconfident levels.

    calibration = {
      "bt_cc": {
        "high":   {"total": 45, "accepted": 28, "rate": 0.62, "ok": True},
        "medium": {"total": 30, "accepted": 18, "rate": 0.60, "ok": True},
        "low":    {"total": 15, "accepted":  3, "rate": 0.20, "ok": True},
      },
      ...
    }
    """
    calibration: dict = {}
    thresholds = {"high": _HIGH_CONF_MIN_ACCEPT_RATE, "medium": _MED_CONF_MIN_ACCEPT_RATE, "low": 0}

    try:
        rows = db.execute(text("""
            SELECT matrix_key, ai_confidence,
                   COUNT(*) as total,
                   SUM(CASE WHEN analyst_action = 'accept' THEN 1 ELSE 0 END) as accepted
            FROM matrix_ai_calibration_log
            WHERE project_id = :pid
            GROUP BY matrix_key, ai_confidence
        """), {"pid": project_id}).fetchall()

        for row in rows:
            mkey, conf, total, accepted = row
            if mkey not in calibration:
                calibration[mkey] = {}

            rate = round(accepted / total, 4) if total > 0 else None
            min_rate = thresholds.get(conf, 0)
            calibration[mkey][conf] = {
                "total":    total,
                "accepted": accepted,
                "rate":     rate,
                "ok":       (total < _MIN_SAMPLES_FOR_CALIBRATION) or
                            (rate is None) or
                            (rate >= min_rate),
                "calibrated": total >= _MIN_SAMPLES_FOR_CALIBRATION,
            }
    except Exception as e:
        logger.warning("ai_calibration: compute failed: %s", e)

    return calibration


def apply_calibration(db: Session, project_id: int) -> dict:
    """
    Persist calibration results in app_settings as JSON blob.
    Called weekly by the calibration scheduler.
    Returns calibration dict.
    """
    calibration = compute_calibration(db, project_id)
    try:
        from core.models import set_setting
        key = f"ai_calibration.matrix.{project_id}"
        set_setting(db, key, json.dumps({
            "computed_at": utcnow().isoformat(),
            "calibration": calibration,
        }), user_id=None)
        db.flush()
        logger.info(
            "ai_calibration: applied for project %d — %d matrix types",
            project_id, len(calibration),
        )
    except Exception as e:
        logger.warning("ai_calibration: persist failed: %s", e)
    return calibration


def get_calibration_report(db: Session, project_id: int) -> dict:
    """
    Return the latest calibration report for a project.
    Reads from app_settings cache; falls back to live compute if not cached.
    """
    try:
        from core.models import get_setting
        key  = f"ai_calibration.matrix.{project_id}"
        raw  = get_setting(db, key, "")
        if raw:
            cached = safe_json_field(raw, default={})
            # Re-compute if older than 7 days
            computed_at = datetime.fromisoformat(cached.get("computed_at", "2000-01-01"))
            age_days = (utcnow() - computed_at).days
            if age_days <= 7:
                return cached
    except Exception as e:
                logger.debug("ai_calibration: record failed: %s", e)
    # Live compute
    calibration = compute_calibration(db, project_id)
    return {
        "computed_at": utcnow().isoformat(),
        "calibration": calibration,
        "live":        True,
    }


def get_adjusted_confidence(
    db: Session,
    project_id: int,
    matrix_key: str,
    ai_confidence: str,
) -> str:
    """
    Return the calibrated confidence level.
    If 'high' is overconfident (accept rate < threshold), downgrade to 'medium'.
    Used by _run_single_target to adjust confidence before injecting into proposals.
    """
    try:
        report = get_calibration_report(db, project_id)
        cal = report.get("calibration", {}).get(matrix_key, {}).get(ai_confidence, {})
        if cal.get("calibrated") and not cal.get("ok"):
            # Downgrade one level
            downgrade = {"high": "medium", "medium": "low", "low": "low"}
            adjusted = downgrade.get(ai_confidence, ai_confidence)
            logger.debug(
                "ai_calibration: %s/%s downgraded %s→%s (rate=%.2f)",
                matrix_key, ai_confidence, ai_confidence, adjusted,
                cal.get("rate", 0),
            )
            return adjusted
    except Exception as e:
                logger.debug("ai_calibration: compute failed: %s", e)
    return ai_confidence
