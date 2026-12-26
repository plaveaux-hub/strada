"""
TIF API v1 — Temporal Intelligence Framework Phase 1 (v0.23)

Base: /api/v1/projects/{project_id}/tif
"""

import logging
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session
from packages.core.auth.api_deps import require_api_user

from core.database import get_db
from core.auth import get_current_user
from core.api_helpers import get_api_key
from packages.tif.services.tif_service import (
    record_signal_revision,
    get_signal_revisions,
    create_projection,
    realize_projection,
    get_projections,
    compute_dc_metrics,
    compute_all_dc_metrics,
    compute_dc_metrics_phase2,
    compute_all_dc_metrics_phase2,
    compute_dm_performance_profile,
    get_tif_summary,
    get_project_tif_overview,
)

logger = logging.getLogger("strada.tif.api")

router = APIRouter(
    prefix="/api/v1/projects/{project_id}/tif",
    tags=["tif"],
)


# ── Pydantic models ───────────────────────────────────────────────────────────

class SignalRevisionRequest(BaseModel):
    signal_id:       int
    revised_by:      Optional[int] = None
    revision_type:   str  # late_arrival_fact | analytical_reinterpretation
    field_changed:   str
    old_value:       Optional[str] = None
    new_value:       Optional[str] = None
    knowledge_date:  Optional[str] = None  # ISO date
    revision_reason: Optional[str] = None


class ProjectionRequest(BaseModel):
    dc_anchor_id:    str
    analyst_id:      Optional[int] = None
    horizon_periods: int = 2
    horizon_date:    Optional[str] = None  # ISO date
    projected_state: dict
    projection_basis: Optional[str] = None


class RealizeRequest(BaseModel):
    realized_state: dict


# ── Signal Revisions ──────────────────────────────────────────────────────────

@router.post("/revisions")
def create_revision(
    project_id: int,
    body: SignalRevisionRequest,
    db: Session = Depends(get_db),
    current_user = Depends(require_api_user),
):
    """Record a signal revision (late arrival fact or analytical reinterpretation)."""
    kd = None
    if body.knowledge_date:
        try:
            kd = datetime.fromisoformat(body.knowledge_date)
        except ValueError:
            raise HTTPException(status_code=422, detail="Invalid knowledge_date format")

    rev = record_signal_revision(
        db,
        signal_id       = body.signal_id,
        project_id      = project_id,
        revised_by      = body.revised_by,
        revision_type   = body.revision_type,
        field_changed   = body.field_changed,
        old_value       = body.old_value,
        new_value       = body.new_value,
        knowledge_date  = kd,
        revision_reason = body.revision_reason,
    )
    db.commit()
    return {"data": {"id": rev.id, "signal_id": rev.signal_id, "revision_type": rev.revision_type}}


@router.get("/signals/{signal_id}/revisions")
def list_revisions(
    project_id: int,
    signal_id: int,
    db: Session = Depends(get_db),
):
    """All revisions for a signal, chronological."""
    revisions = get_signal_revisions(db, signal_id=signal_id, project_id=project_id)
    return {"data": revisions, "meta": {"total": len(revisions)}}


# ── Future Projections ────────────────────────────────────────────────────────

@router.post("/projections")
def create_proj(
    project_id: int,
    body: ProjectionRequest,
    db: Session = Depends(get_db),
    current_user = Depends(require_api_user),
):
    """Create a forward projection for a DC anchor."""
    hd = None
    if body.horizon_date:
        try:
            hd = datetime.fromisoformat(body.horizon_date)
        except ValueError:
            raise HTTPException(status_code=422, detail="Invalid horizon_date format")

    try:
      proj = create_projection(
        db,
        project_id       = project_id,
        dc_anchor_id     = body.dc_anchor_id,
        analyst_id       = body.analyst_id,
        horizon_periods  = body.horizon_periods,
        projected_state  = body.projected_state,
        projection_basis = body.projection_basis,
        horizon_date     = hd,
      )
    except ValueError as _ve:
        raise HTTPException(status_code=422, detail=str(_ve))
    db.commit()
    return {"data": {"id": proj.id, "dc_anchor_id": proj.dc_anchor_id}}


@router.get("/projections")
def list_projections(
    project_id: int,
    dc_anchor_id: Optional[str] = Query(None),
    include_realized: bool = Query(True),
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    """List projections for the project, optionally filtered by DC anchor."""
    data = get_projections(
        db,
        project_id       = project_id,
        dc_anchor_id     = dc_anchor_id,
        include_realized = include_realized,
        limit            = limit,
    )
    return {"data": data, "meta": {"total": len(data)}}


@router.post("/projections/{projection_id}/realize")
def realize_proj(
    project_id: int,
    projection_id: int,
    body: RealizeRequest,
    db: Session = Depends(get_db),
    current_user = Depends(require_api_user),
):
    """Fill in the realized state for a past projection and compute accuracy."""
    proj = realize_projection(
        db,
        projection_id  = projection_id,
        project_id     = project_id,
        realized_state = body.realized_state,
    )
    if not proj:
        raise HTTPException(
            status_code=404,
            detail="Projection not found or already realized",
        )
    db.commit()
    return {
        "data": {
            "id":            proj.id,
            "accuracy_score": proj.accuracy_score,
            "realized_at":   proj.realized_at.isoformat()[:10] if proj.realized_at else None,
        }
    }


# ── Metrics ───────────────────────────────────────────────────────────────────

@router.post("/compute")
def compute_metrics(
    project_id: int,
    dc_anchor_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    current_user = Depends(require_api_user),
):
    """
    Compute/refresh TIF metrics.
    - dc_anchor_id provided → compute for that DC only
    - omitted → compute for all DC anchors with validated signals
    """
    if dc_anchor_id:
        result = compute_dc_metrics(db, project_id=project_id, dc_anchor_id=dc_anchor_id)
        db.commit()
        return {"data": result}
    else:
        results = compute_all_dc_metrics(db, project_id=project_id)
        return {"data": results, "meta": {"dc_count": len(results)}}


@router.get("/summary")
def tif_summary(
    project_id: int,
    dc_anchor_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
):
    """
    TIF summary.
    - dc_anchor_id provided → metrics for that DC
    - omitted → project-level overview
    """
    if dc_anchor_id:
        data = get_tif_summary(db, project_id=project_id, dc_anchor_id=dc_anchor_id)
    else:
        data = get_project_tif_overview(db, project_id=project_id)
    return {"data": data}


class _GenerateProjectionBody(BaseModel):
    dc_anchor_id:    str
    horizon_periods: int = 2


@router.post("/projections/generate", response_class=JSONResponse)
def generate_ai_projection(
    request: Request,
    project_id: int,
    body: _GenerateProjectionBody,
    db: Session = Depends(get_db),
):
    """
    AI-02: Generate a TIF chain-of-thought projection for a DC anchor.

    Minimum 2 points of DCStateHistory required.
    Confidence is set automatically based on data density:
      < 3 points → low | 3-5 → medium | ≥ 6 → high
    """
    user = get_current_user(request, db)
    if not user:
        raise HTTPException(status_code=401, detail="Not authenticated")

    from core.auth import get_project_role
    if get_project_role(db, user, project_id) not in ("admin", "analyst"):
        raise HTTPException(status_code=403, detail="Only an analyst or a project admin can generate a projection")

    dc_anchor_id    = body.dc_anchor_id
    horizon_periods = body.horizon_periods

    if not dc_anchor_id:
        raise HTTPException(status_code=422, detail="dc_anchor_id required")

    api_key = ""
    try:
        api_key = get_api_key(db)
        if not api_key:
            api_key = get_api_key(db)
    except Exception as _exc:  # noqa: silent — intentional fallback
        logging.getLogger(__name__).debug("ignored: %s", _exc)
    from core.pipeline._anthropic import BACKEND_ANTHROPIC, _get_backend_config
    if not api_key and _get_backend_config(db).get("backend") == BACKEND_ANTHROPIC:   # a local Ollama needs no key
        raise HTTPException(status_code=400, detail="No Anthropic API key configured")

    from packages.tif.services.tif_agent_service import generate_tif_projection

    try:
        result = generate_tif_projection(
            db,
            project_id      = project_id,
            dc_anchor_id    = dc_anchor_id,      # an anchor id, or n:<native id> (V75-7b)
            api_key         = api_key,
            horizon_periods = horizon_periods,
            analyst_id      = user.id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    if not result.get("ok"):
        raise HTTPException(status_code=422, detail=result.get("error", "Projection failed"))

    return JSONResponse(result)


@router.get("/projections/{dc_anchor_id}/trajectory", response_class=JSONResponse)
def get_dc_trajectory_context(
    request: Request,
    project_id: int,
    dc_anchor_id: str,
    db: Session = Depends(get_db),
):
    """
    Return the trajectory context for a DC — used by the UI to show
    data density and readiness for AI projection.
    Now includes TIF Phase 2 analytics (EWMA, pattern, changepoints).
    """
    user = get_current_user(request, db)
    if not user:
        raise HTTPException(status_code=401, detail="Not authenticated")

    from packages.tif.services.tif_agent_service import build_dc_trajectory_context

    try:
        ctx = build_dc_trajectory_context(
            db, project_id=project_id, dc_anchor_id=dc_anchor_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return JSONResponse(ctx)


@router.get("/projections/{dc_anchor_id}/analytics", response_class=JSONResponse)
def get_dc_analytics(
    request: Request,
    project_id: int,
    dc_anchor_id: str,
    db: Session = Depends(get_db),
):
    """
    TIF Phase 2 — Return pre-computed EWMA + pattern analytics for a DC.

    Lighter than /trajectory — returns only the analytics block without
    the full history and signal lists.

    Response:
        {ok, dc_anchor_id, pattern, ewma_summary, changepoints, chain_summary}
    """
    user = get_current_user(request, db)
    if not user:
        raise HTTPException(status_code=401, detail="Not authenticated")

    from packages.tif.services.tif_agent_service import build_dc_trajectory_context

    ctx = build_dc_trajectory_context(
        db, project_id=project_id, dc_anchor_id=dc_anchor_id,
    )
    if ctx.get("insufficient"):
        return JSONResponse({
            "ok":             False,
            "dc_anchor_id":   dc_anchor_id,
            "error":          ctx.get("error"),
            "history_points": ctx.get("history_points", 0),
            "min_required":   ctx.get("min_required", 2),
        })

    analytics = ctx.get("analytics", {})
    return JSONResponse({
        "ok":           True,
        "dc_anchor_id": dc_anchor_id,
        "pattern":      analytics.get("pattern", {}),
        "ewma_summary": analytics.get("ewma_summary", {}),
        "changepoints": analytics.get("changepoints", []),
        "chain_summary": analytics.get("chain_summary", ""),
        "history_points": ctx.get("history_points"),
        "confidence_tier": ctx.get("confidence_tier"),
    })


@router.get("/windows")
def list_windows(
    project_id: int,
    limit: int = Query(100, ge=1, le=500),
    db: Session = Depends(get_db),
):
    """
    Latest DCPerformanceWindow record per DC anchor for this project.
    Used by the SDRI TIF tab table.
    """
    from core.models import DCPerformanceWindow, DOMNode
    from sqlalchemy import func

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
        .order_by(DCPerformanceWindow.dc_anchor_id)
        .limit(limit)
        .all()
    )

    result = []
    for w in windows:
        dn = db.query(DOMNode).filter(DOMNode.id == w.dc_anchor_id).first()
        result.append({
            "dc_anchor_id":              w.dc_anchor_id,
            "dc_name":                   dn.label_en if dn else w.dc_anchor_id,
            "computed_at":               w.computed_at.isoformat()[:16],
            "window_n":                  w.window_n,
            "predictive_accuracy":       w.predictive_accuracy,
            "stability_index":           w.stability_index,
            "silent_drift":              bool(w.silent_drift),
            "factual_revision_rate":     w.factual_revision_rate,
            "interpretive_revision_rate": w.interpretive_revision_rate,
            "response_velocity_days":    w.response_velocity_days,
            "decision_count":            w.decision_count,
            "effective_decisions":       w.effective_decisions,
        })
    return {"data": result, "meta": {"total": len(result)}}


# ── Phase 2 Endpoints ─────────────────────────────────────────────────────────

@router.post("/compute-phase2")
def compute_phase2(
    project_id: int,
    dc_anchor_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    current_user = Depends(require_api_user),
):
    """
    Compute Phase 2 TIF metrics (response velocity + decision effectiveness).
    - dc_anchor_id provided → single DC
    - omitted → all DC anchors + DM Performance Profile
    """
    if dc_anchor_id:
        result = compute_dc_metrics_phase2(
            db, project_id=project_id, dc_anchor_id=dc_anchor_id
        )
        db.commit()
        return {"data": result}
    else:
        result = compute_all_dc_metrics_phase2(db, project_id=project_id)
        return {"data": result}


@router.get("/profile")
def dm_performance_profile(
    project_id: int,
    db: Session = Depends(get_db),
):
    """
    Data Management Performance Profile — 7-dimension radar chart data.
    Requires Phase 2 metrics to have been computed at least once.
    Returns normalized scores (0.0–1.0) per dimension + global score.
    """
    profile = compute_dm_performance_profile(db, project_id=project_id)
    return {"data": profile}
