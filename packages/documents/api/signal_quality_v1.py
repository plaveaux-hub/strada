"""
signal_quality_v1.py — AI-06: Signal detection quality API.

GET /api/v1/projects/{project_id}/signal-quality
    ?collection_run_id=N  (optional filter)

Returns full quality metrics payload for the project settings dashboard.
Role: analyst minimum (readers excluded — quality data is operational).
"""

import logging
from typing import Optional

from fastapi import APIRouter, Depends, Request, Query
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from core.database import get_db
from core.auth import get_current_user, get_project_role
from core.errors import internal_error_ref

logger = logging.getLogger("strada.signal_quality")

router = APIRouter(
    prefix="/api/v1/projects/{project_id}",
    tags=["signal-quality"],
)


@router.get("/signal-quality", response_class=JSONResponse)
def get_signal_quality(
    request: Request,
    project_id: int,
    collection_run_id: Optional[int] = Query(default=None),
    db: Session = Depends(get_db),
):
    """
    Compute and return signal detection quality metrics for this project.

    Metrics include:
    - Confusion matrices (Precision mode / Coverage mode)
    - Accuracy / Precision / Recall / F1 for both thresholds
    - Confidence × decision cross-tab
    - Breakdown by PPSD dimension, signal class, assertion type
    - Temporal trend by CollectionRun
    - Automatic calibration recommendations
    """
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"ok": False, "error": "Not authenticated"}, status_code=401)

    role = get_project_role(db, user, project_id)
    # semantic_engineer is the primary consumer of this dashboard
    if not role or role == "readonly":
        return JSONResponse({"ok": False, "error": "Analyst or Semantic Engineer role required"}, status_code=403)

    try:
        from packages.documents.services.signal_quality_service import get_signal_quality_metrics
        metrics = get_signal_quality_metrics(
            db,
            project_id=project_id,
            collection_run_id=collection_run_id,
        )
        return JSONResponse({"ok": True, **metrics})
    except Exception as exc:
        logger.error("signal_quality: failed for project %d: %s", project_id, exc)
        return JSONResponse(
            {"ok": False, "error": "Failed to compute quality metrics"},
            status_code=500,
        )


@router.get("/signal-calibration", response_class=JSONResponse)
def get_signal_calibration(
    request: Request,
    project_id: int,
    days_back: int = 30,
    db: Session = Depends(get_db),
):
    """
    R-CAL-2: Return the signal calibration report for the project.

    Query params:
      days_back (int, default 30) — lookback window in days
    """
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"ok": False, "error": "Not authenticated"}, status_code=401)

    role = get_project_role(db, user, project_id)
    if not role or role == "readonly":
        return JSONResponse({"ok": False, "error": "Analyst or Semantic Engineer role required"}, status_code=403)

    try:
        from packages.decisions.services.signal_calibration_service import (
            get_calibration_report, get_recalibration_recommendations,
        )
        report = get_calibration_report(db, project_id, days_back=days_back)
        recs   = get_recalibration_recommendations(report)
        return JSONResponse({"ok": True, **report.to_dict(), "recommendations": recs})
    except Exception as exc:
        logger.error("signal_calibration: project %d: %s", project_id, exc, exc_info=True)
        return JSONResponse({"ok": False, "error": internal_error_ref(exc)}, status_code=500)


# ══════════════════════════════════════════════════════════════════════════════
# R-LLM-2 — Golden Dataset endpoints
# ══════════════════════════════════════════════════════════════════════════════

@router.get("/golden-signals", response_class=JSONResponse)
def list_golden_signals(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
):
    """Return all golden signal annotations for a project."""
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"ok": False, "error": "Not authenticated"}, status_code=401)
    role = get_project_role(db, user, project_id)
    if not role or role == "readonly":
        return JSONResponse({"ok": False, "error": "Analyst role required"}, status_code=403)
    try:
        from packages.decisions.services.golden_dataset_service import (
            get_golden_signals, get_dataset_summary,
        )
        signals = get_golden_signals(db, project_id)
        summary = get_dataset_summary(db, project_id)
        return JSONResponse({"ok": True, "signals": signals, "summary": summary})
    except Exception as e:
        logger.error("list_golden_signals: %s", e, exc_info=True)
        return JSONResponse({"ok": False, "error": internal_error_ref(e)}, status_code=500)


@router.post("/golden-signals", response_class=JSONResponse)
async def annotate_golden_signal(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
):
    """
    Annotate a signal as a golden dataset entry.

    Body (JSON):
      signal_id              int      (required)
      judgment               str      correct|false_positive|misclassified|incomplete
      expected_dc_anchor_id  str      (optional override)
      notes                  str      (optional)
    """
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"ok": False, "error": "Not authenticated"}, status_code=401)
    role = get_project_role(db, user, project_id)
    if not role or role == "readonly":
        return JSONResponse({"ok": False, "error": "Analyst role required"}, status_code=403)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "Invalid JSON body"}, status_code=400)
    try:
        from packages.decisions.services.golden_dataset_service import annotate_signal
        gid = annotate_signal(
            db,
            project_id        = project_id,
            signal_id         = body.get("signal_id"),
            judgment          = body.get("judgment", "correct"),
            annotated_by      = user.id,
            expected_dc_anchor_id  = body.get("expected_dc_anchor_id"),
            expected_ppsd_dimension= body.get("expected_ppsd_dimension"),
            expected_direction     = body.get("expected_direction"),
            expected_intensity     = body.get("expected_intensity"),
            notes             = body.get("notes"),
        )
        return JSONResponse({"ok": True, "golden_signal_id": gid})
    except ValueError as ve:
        return JSONResponse({"ok": False, "error": str(ve)}, status_code=400)
    except Exception as e:
        logger.error("annotate_golden_signal: %s", e, exc_info=True)
        return JSONResponse({"ok": False, "error": internal_error_ref(e)}, status_code=500)


@router.get("/golden-signals/metrics", response_class=JSONResponse)
def golden_pipeline_metrics(
    request: Request,
    project_id: int,
    analysis_run_id: int = None,
    llm_backend: str = None,
    db: Session = Depends(get_db),
):
    """Compute pipeline precision/recall against the golden dataset."""
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"ok": False, "error": "Not authenticated"}, status_code=401)
    role = get_project_role(db, user, project_id)
    if not role or role == "readonly":
        return JSONResponse({"ok": False, "error": "Analyst role required"}, status_code=403)
    try:
        from packages.decisions.services.golden_dataset_service import compute_pipeline_metrics
        return JSONResponse(compute_pipeline_metrics(
            db, project_id,
            analysis_run_id=analysis_run_id,
            llm_backend=llm_backend,
        ))
    except Exception as e:
        return JSONResponse({"ok": False, "error": internal_error_ref(e)}, status_code=500)


# ══════════════════════════════════════════════════════════════════════════════
# R-LLM-3 — RAG Quality endpoint
# ══════════════════════════════════════════════════════════════════════════════

@router.get("/rag-quality", response_class=JSONResponse)
def rag_quality(
    request: Request,
    project_id: int,
    k: int = 15,
    db: Session = Depends(get_db),
):
    """Compute precision@k and recall@k on RAG glossary retrievals."""
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"ok": False, "error": "Not authenticated"}, status_code=401)
    role = get_project_role(db, user, project_id)
    if not role or role == "readonly":
        return JSONResponse({"ok": False, "error": "Analyst or SE role required"}, status_code=403)
    try:
        from packages.decisions.services.rag_quality_service import run_rag_quality_check
        return JSONResponse(run_rag_quality_check(db, project_id, k=k))
    except Exception as e:
        logger.error("rag_quality: %s", e, exc_info=True)
        return JSONResponse({"ok": False, "error": internal_error_ref(e)}, status_code=500)


# ══════════════════════════════════════════════════════════════════════════════
# R-LLM-4 — Backend Equivalence endpoint
# ══════════════════════════════════════════════════════════════════════════════

@router.get("/backend-equivalence", response_class=JSONResponse)
def backend_equivalence(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
):
    """Compute Anthropic vs Ollama signal divergence for this project."""
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"ok": False, "error": "Not authenticated"}, status_code=401)
    role = get_project_role(db, user, project_id)
    if not role or role == "readonly":
        return JSONResponse({"ok": False, "error": "Analyst role required"}, status_code=403)
    try:
        from packages.decisions.services.backend_equivalence_service import (
            compute_backend_equivalence,
        )
        return JSONResponse(compute_backend_equivalence(db, project_id))
    except Exception as e:
        logger.error("backend_equivalence: %s", e, exc_info=True)
        return JSONResponse({"ok": False, "error": internal_error_ref(e)}, status_code=500)


# ══════════════════════════════════════════════════════════════════════════════
# R-LLM-7 — Shadow Prompt Log endpoint
# ══════════════════════════════════════════════════════════════════════════════

@router.get("/shadow-prompt-log", response_class=JSONResponse)
def shadow_prompt_log(
    request: Request,
    project_id: int,
    limit: int = 50,
    db: Session = Depends(get_db),
):
    """Return recent shadow prompt comparison log entries."""
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"ok": False, "error": "Not authenticated"}, status_code=401)
    role = get_project_role(db, user, project_id)
    if not role or role == "readonly":
        return JSONResponse({"ok": False, "error": "Analyst role required"}, status_code=403)
    try:
        from sqlalchemy import text
        rows = db.execute(text("""
            SELECT
                id, passage_id, analysis_run_id,
                champion_prompt_ver, champion_signals, champion_dc_anchors,
                challenger_prompt_ver, challenger_signals, challenger_dc_anchors,
                dc_overlap_pct, signal_count_delta, logged_at
            FROM shadow_prompt_log
            WHERE project_id = :pid
            ORDER BY logged_at DESC
            LIMIT :limit
        """), {"pid": project_id, "limit": limit}).fetchall()

        entries = [dict(r._mapping) for r in rows]

        # Aggregate summary
        if entries:
            avg_overlap = sum(e["dc_overlap_pct"] or 0 for e in entries) / len(entries)
            avg_delta   = sum(e["signal_count_delta"] or 0 for e in entries) / len(entries)
        else:
            avg_overlap = avg_delta = None

        return JSONResponse({
            "ok": True,
            "entries": entries,
            "summary": {
                "total_comparisons":  len(entries),
                "avg_dc_overlap_pct": round(avg_overlap, 3) if avg_overlap is not None else None,
                "avg_signal_delta":   round(avg_delta,   2) if avg_delta   is not None else None,
            }
        })
    except Exception as e:
        return JSONResponse({"ok": False, "error": internal_error_ref(e)}, status_code=500)


# ══════════════════════════════════════════════════════════════════════════════
# R-CAL-3 — EUF Threshold Calibration endpoint
# ══════════════════════════════════════════════════════════════════════════════

@router.get("/euf-calibration", response_class=JSONResponse)
def euf_calibration(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
):
    """R-CAL-3: Empirical EUF threshold calibration report."""
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"ok": False, "error": "Not authenticated"}, status_code=401)
    role = get_project_role(db, user, project_id)
    if not role or role == "readonly":
        return JSONResponse({"ok": False, "error": "Analyst role required"}, status_code=403)
    try:
        from packages.decisions.services.euf_calibration_service import get_euf_calibration_report
        return JSONResponse(get_euf_calibration_report(db, project_id))
    except Exception as e:
        logger.error("euf_calibration: %s", e, exc_info=True)
        return JSONResponse({"ok": False, "error": internal_error_ref(e)}, status_code=500)


# ══════════════════════════════════════════════════════════════════════════════
# WP12 — Longitudinal Metrics endpoint
# ══════════════════════════════════════════════════════════════════════════════

@router.get("/longitudinal-metrics", response_class=JSONResponse)
def longitudinal_metrics(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
):
    """WP12: DOM-DL longitudinal quality KPIs — closure rate, validation delay, etc."""
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"ok": False, "error": "Not authenticated"}, status_code=401)
    role = get_project_role(db, user, project_id)
    if not role:
        return JSONResponse({"ok": False, "error": "Access denied"}, status_code=403)
    try:
        from packages.decisions.services.longitudinal_metrics_service import get_longitudinal_report
        return JSONResponse(get_longitudinal_report(db, project_id))
    except Exception as e:
        logger.error("longitudinal_metrics: %s", e, exc_info=True)
        return JSONResponse({"ok": False, "error": internal_error_ref(e)}, status_code=500)


# ══════════════════════════════════════════════════════════════════════════════
# WP12 — AppSettings audit log endpoint
# ══════════════════════════════════════════════════════════════════════════════

@router.get("/settings-log", response_class=JSONResponse)
def settings_audit_log(
    request: Request,
    project_id: int,
    prefix: str = "dom_dl",
    limit: int = 50,
    db: Session = Depends(get_db),
):
    """WP12: Return versioned history of AppSettings changes for dom_dl.* keys."""
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"ok": False, "error": "Not authenticated"}, status_code=401)
    role = get_project_role(db, user, project_id)
    if not role or role == "readonly":
        return JSONResponse({"ok": False, "error": "Analyst role required"}, status_code=403)
    try:
        from sqlalchemy import text
        rows = db.execute(text("""
            SELECT asl.id, asl.key, asl.old_value, asl.new_value,
                   asl.changed_at, asl.reason, asl.tenant_id,
                   u.display_name AS changed_by
            FROM appsetting_log asl
            LEFT JOIN users u ON u.id = asl.changed_by
            WHERE asl.key LIKE :prefix
            ORDER BY asl.changed_at DESC
            LIMIT :limit
        """), {"prefix": prefix + ".%", "limit": limit}).fetchall()
        return JSONResponse({
            "ok":      True,
            "entries": [dict(r._mapping) for r in rows],
            "total":   len(rows),
        })
    except Exception as e:
        return JSONResponse({"ok": False, "error": internal_error_ref(e)}, status_code=500)
