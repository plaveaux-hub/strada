"""
packages/decisions/services/golden_dataset_service.py
──────────────────────────────────────────────────────
R-LLM-2 — Golden Dataset Management

Provides annotation, retrieval, and reporting for the golden signal dataset.

The golden dataset is a curated subset of signals manually annotated as
ground truth. It enables empirical measurement of:
  - Pipeline precision/recall (R-LLM-3)
  - Backend equivalence (R-LLM-4)
  - Prompt A/B testing evaluation (R-LLM-7)

Public API
----------
  annotate_signal(db, project_id, signal_id, judgment, *, annotated_by, ...)
      → int (golden signal id)

  get_golden_signals(db, project_id)
      → list[dict]

  get_dataset_summary(db, project_id)
      → dict

  compute_pipeline_metrics(db, project_id, *, analysis_run_id)
      → dict  (precision, recall, f1 per judgment type)
"""

from __future__ import annotations
from core.timeutil import utcnow

import logging
from typing import Optional
from sqlalchemy import text
from sqlalchemy.orm import Session

logger = logging.getLogger("strada.golden_dataset")

# Valid judgment values
JUDGMENTS = ("correct", "false_positive", "misclassified", "incomplete")


def annotate_signal(
    db: Session,
    project_id: int,
    signal_id: Optional[int],
    judgment: str,
    *,
    annotated_by: Optional[int] = None,
    expected_dc_anchor_id: Optional[str] = None,
    expected_ppsd_dimension: Optional[str] = None,
    expected_direction: Optional[str] = None,
    expected_intensity: Optional[str] = None,
    description: Optional[str] = None,
    raw_excerpt: Optional[str] = None,
    notes: Optional[str] = None,
    analysis_run_id: Optional[int] = None,
    source_passage_id: Optional[int] = None,
) -> int:
    """
    Add or update a golden signal annotation.

    If signal_id already has an annotation for this project, the existing
    row is updated (idempotent). Otherwise a new row is inserted.

    Returns the golden_signal id.
    """
    if judgment not in JUDGMENTS:
        raise ValueError(f"judgment must be one of {JUDGMENTS}, got '{judgment}'")

    # Try to pull metadata from the source signal if not provided
    if signal_id and not (description or expected_dc_anchor_id):
        try:
            from core.models import Signal
            sig = db.query(Signal).filter(
                Signal.id == signal_id,
                Signal.project_id == project_id,
            ).first()
            if sig:
                description            = description or sig.description
                raw_excerpt            = raw_excerpt or sig.raw_excerpt
                expected_dc_anchor_id  = expected_dc_anchor_id or sig.dc_anchor_id
                expected_ppsd_dimension= expected_ppsd_dimension or sig.ppsd_dimension
                expected_direction     = expected_direction or sig.direction
                expected_intensity     = expected_intensity or sig.intensity
                analysis_run_id        = analysis_run_id or sig.analysis_run_id
                source_passage_id      = source_passage_id or sig.source_passage_id
        except Exception as e:
            logger.debug("annotate_signal: could not enrich from Signal: %s", e)

    # Check for existing annotation
    existing = db.execute(text("""
        SELECT id FROM golden_signals
        WHERE project_id = :pid AND signal_id = :sid
        LIMIT 1
    """), {"pid": project_id, "sid": signal_id}).fetchone()

    now = utcnow().isoformat()

    if existing:
        db.execute(text("""
            UPDATE golden_signals SET
                judgment               = :judgment,
                expected_dc_anchor_id  = :dc,
                expected_ppsd_dimension= :ppsd,
                expected_direction     = :direction,
                expected_intensity     = :intensity,
                description            = :description,
                raw_excerpt            = :excerpt,
                annotated_by           = :annotated_by,
                annotated_at           = :now,
                notes                  = :notes
            WHERE id = :id
        """), {
            "judgment": judgment, "dc": expected_dc_anchor_id,
            "ppsd": expected_ppsd_dimension, "direction": expected_direction,
            "intensity": expected_intensity, "description": description,
            "excerpt": raw_excerpt, "annotated_by": annotated_by,
            "now": now, "notes": notes, "id": existing[0],
        })
        db.commit()
        return existing[0]

    row = db.execute(text("""
        INSERT INTO golden_signals (
            project_id, signal_id, judgment,
            expected_dc_anchor_id, expected_ppsd_dimension,
            expected_direction, expected_intensity,
            description, raw_excerpt,
            annotated_by, annotated_at, notes,
            analysis_run_id, source_passage_id
        ) VALUES (
            :pid, :sid, :judgment,
            :dc, :ppsd, :direction, :intensity,
            :description, :excerpt,
            :annotated_by, :now, :notes,
            :run_id, :passage_id
        )
    """), {
        "pid": project_id, "sid": signal_id, "judgment": judgment,
        "dc": expected_dc_anchor_id, "ppsd": expected_ppsd_dimension,
        "direction": expected_direction, "intensity": expected_intensity,
        "description": description, "excerpt": raw_excerpt,
        "annotated_by": annotated_by, "now": now, "notes": notes,
        "run_id": analysis_run_id, "passage_id": source_passage_id,
    })
    db.commit()
    return row.lastrowid


def get_golden_signals(db: Session, project_id: int) -> list[dict]:
    """Return all golden signals for a project, most recent first."""
    rows = db.execute(text("""
        SELECT
            g.id, g.signal_id, g.judgment,
            g.expected_dc_anchor_id, g.expected_ppsd_dimension,
            g.expected_direction, g.expected_intensity,
            g.description, g.raw_excerpt,
            g.annotated_by, g.annotated_at, g.notes,
            g.analysis_run_id,
            u.display_name AS annotator_name,
            s.dc_anchor_id AS actual_dc_anchor_id,
            s.ppsd_dimension AS actual_ppsd_dimension,
            s.direction AS actual_direction,
            s.llm_backend, s.llm_model_id, s.llm_prompt_ver
        FROM golden_signals g
        LEFT JOIN users u ON u.id = g.annotated_by
        LEFT JOIN signals s ON s.id = g.signal_id
        WHERE g.project_id = :pid
        ORDER BY g.annotated_at DESC
    """), {"pid": project_id}).fetchall()

    return [dict(row._mapping) for row in rows]


def get_dataset_summary(db: Session, project_id: int) -> dict:
    """Return aggregate statistics on the golden dataset."""
    rows = db.execute(text("""
        SELECT judgment, COUNT(*) as cnt
        FROM golden_signals
        WHERE project_id = :pid
        GROUP BY judgment
    """), {"pid": project_id}).fetchall()

    counts = {r[0]: r[1] for r in rows}
    total  = sum(counts.values())
    correct = counts.get("correct", 0)

    return {
        "total":           total,
        "correct":         correct,
        "false_positive":  counts.get("false_positive",  0),
        "misclassified":   counts.get("misclassified",   0),
        "incomplete":      counts.get("incomplete",       0),
        "precision":       round(correct / total, 3) if total else None,
    }


def compute_pipeline_metrics(
    db: Session,
    project_id: int,
    *,
    analysis_run_id: Optional[int] = None,
    llm_backend: Optional[str] = None,
) -> dict:
    """
    Compare pipeline output against the golden dataset.

    For each golden signal:
      - If the pipeline produced a signal with the same dc_anchor_id
        on the same passage → True Positive
      - If the golden signal is 'correct' but no matching signal exists
        in the run → False Negative
      - If the pipeline produced a signal on the passage but with the
        wrong dc_anchor_id → False Positive (misclassification)

    Parameters
    ----------
    analysis_run_id : if provided, limit comparison to that run
    llm_backend     : if provided, filter signals by backend

    Returns precision, recall, f1, and per-DC breakdown.
    """
    from core.models import Signal

    golden = get_golden_signals(db, project_id)
    if not golden:
        return {"ok": False, "error": "No golden signals annotated yet"}

    # Build set of (passage_id, dc_anchor_id) for the pipeline run
    q = db.query(
        Signal.source_passage_id,
        Signal.dc_anchor_id,
    ).filter(
        Signal.project_id == project_id,
        Signal.status == "validated",
    )
    if analysis_run_id:
        q = q.filter(Signal.analysis_run_id == analysis_run_id)
    if llm_backend:
        q = q.filter(Signal.llm_backend == llm_backend)

    pipeline_pairs = {(r[0], r[1]) for r in q.all()}

    tp = fp = fn = 0
    by_dc: dict[str, dict] = {}

    for g in golden:
        if g["judgment"] != "correct":
            continue
        dc   = g["expected_dc_anchor_id"]
        pid  = g.get("source_passage_id")
        pair = (pid, dc)
        by_dc.setdefault(dc, {"tp": 0, "fn": 0})
        if pair in pipeline_pairs:
            tp += 1
            by_dc[dc]["tp"] += 1
        else:
            fn += 1
            by_dc[dc]["fn"] += 1

    # False positives: pipeline signals on golden passages with wrong DC
    golden_passages = {g.get("source_passage_id") for g in golden if g["judgment"] == "correct"}
    golden_pairs    = {
        (g.get("source_passage_id"), g["expected_dc_anchor_id"])
        for g in golden if g["judgment"] == "correct"
    }
    for pair in pipeline_pairs:
        if pair[0] in golden_passages and pair not in golden_pairs:
            fp += 1

    precision = round(tp / (tp + fp), 3) if (tp + fp) > 0 else None
    recall    = round(tp / (tp + fn), 3) if (tp + fn) > 0 else None
    f1        = (round(2 * precision * recall / (precision + recall), 3)
                 if precision and recall and (precision + recall) > 0 else None)

    return {
        "ok":        True,
        "tp":        tp, "fp": fp, "fn": fn,
        "precision": precision,
        "recall":    recall,
        "f1":        f1,
        "support":   len([g for g in golden if g["judgment"] == "correct"]),
        "by_dc":     [
            {
                "dc_id":   dc,
                "tp":      v["tp"],
                "fn":      v["fn"],
                "recall":  round(v["tp"] / (v["tp"] + v["fn"]), 3) if (v["tp"] + v["fn"]) > 0 else None,
            }
            for dc, v in sorted(by_dc.items(), key=lambda x: -x[1]["tp"])
        ],
    }
