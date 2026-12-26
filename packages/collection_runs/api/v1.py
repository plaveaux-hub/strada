"""
packages/collection_runs/api/v1.py — CollectionRun REST API (v0.30)

Mounted at: /api/v1/projects/{project_id}/collection-runs
"""

import logging
from typing import Optional

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from packages.core.auth.api_deps import require_api_user

from core.database import get_db
from core.auth import get_current_user
from core.models import ProjectNode, Signal, AnalysisRun

from packages.collection_runs.services.collection_run_service import (
    list_runs, get_run, get_active_run, get_baseline_run,
    create_run, close_run, compute_node_deltas, get_score_delta, to_dict,
)

logger = logging.getLogger("strada.collection_runs.api")

router = APIRouter(
    prefix="/api/v1/projects/{project_id}/collection-runs",
    tags=["collection_runs"],
)


def _require_project(project_id: int, db: Session):
    from core.models import Project
    p = db.get(Project, project_id)
    if not p:
        raise ValueError(f"Project {project_id} not found")
    return p


# ── List / Create ─────────────────────────────────────────────────────────────

@router.get("")
def runs_list(request: Request, project_id: int, db: Session = Depends(get_db),
    current_user = Depends(require_api_user)):
    _require_project(project_id, db)
    runs = list_runs(db, project_id=project_id)
    active = get_active_run(db, project_id=project_id)
    baseline = get_baseline_run(db, project_id=project_id)
    return JSONResponse({
        "data":         [to_dict(r) for r in runs],
        "active_run_id":   active.id if active else None,
        "baseline_run_id": baseline.id if baseline else None,
    })


@router.post("")
async def runs_create(request: Request, project_id: int, db: Session = Depends(get_db),
    current_user = Depends(require_api_user)):
    user = get_current_user(request, db)
    _require_project(project_id, db)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "Invalid JSON body"}, status_code=400)

    period_label = (body.get("period_label") or "").strip()[:100]
    if not period_label:
        return JSONResponse({"error": "period_label is required (max 100 chars)"}, status_code=400)

    run_type = body.get("run_type", "incremental")
    if run_type not in ("baseline", "incremental"):
        return JSONResponse({"error": "run_type must be 'baseline' or 'incremental'"}, status_code=400)

    baseline_run_id = body.get("baseline_run_id")
    if baseline_run_id is not None:
        try:
            baseline_run_id = int(baseline_run_id)
        except (ValueError, TypeError):
            return JSONResponse({"error": "baseline_run_id must be an integer"}, status_code=400)

    try:
        run = create_run(
            db,
            project_id      = project_id,
            period_label    = period_label,
            run_type        = run_type,
            description     = (body.get("description") or "")[:500] or None,
            period_start    = (body.get("period_start") or "")[:20] or None,
            period_end      = (body.get("period_end") or "")[:20] or None,
            baseline_run_id = baseline_run_id,
            created_by      = user.id if user else None,
        )
        db.commit()
        return JSONResponse({"data": to_dict(run)}, status_code=201)
    except ValueError as e:
        db.rollback()
        return JSONResponse({"error": "Invalid request — check parameters"}, status_code=400)
    except Exception:
        db.rollback()
        logger.exception("runs_create failed project=%d", project_id)
        return JSONResponse({"error": "Internal server error"}, status_code=500)


# ── Get / Close ───────────────────────────────────────────────────────────────

@router.get("/active")
def runs_active(request: Request, project_id: int, db: Session = Depends(get_db),
    current_user = Depends(require_api_user)):
    run = get_active_run(db, project_id=project_id)
    if not run:
        return JSONResponse({"data": None})
    return JSONResponse({"data": to_dict(run)})


@router.get("/{run_id}")
def runs_get(request: Request, project_id: int, run_id: int, db: Session = Depends(get_db),
    current_user = Depends(require_api_user)):
    run = get_run(db, project_id=project_id, run_id=run_id)
    if not run:
        return JSONResponse({"error": "Not found"}, status_code=404)
    return JSONResponse({"data": to_dict(run)})


@router.post("/{run_id}/close")
async def runs_close(request: Request, project_id: int, run_id: int, db: Session = Depends(get_db),
    current_user = Depends(require_api_user)):
    body = await request.json() if request.headers.get("content-type") == "application/json" else {}
    snapshot = bool(body.get("snapshot_scores", True)) if body else True
    try:
        run = close_run(db, project_id=project_id, run_id=run_id, snapshot_scores=snapshot)
        db.commit()
        return JSONResponse({"data": to_dict(run)})
    except ValueError as e:
        return JSONResponse({"error": "Invalid request — check parameters"}, status_code=400)
    except Exception:
        db.rollback()
        logger.exception("runs_close failed run=%d", run_id)
        return JSONResponse({"error": "Internal server error"}, status_code=500)


# ── Delta endpoints ───────────────────────────────────────────────────────────

@router.get("/{run_id}/delta/nodes")
def runs_delta_nodes(
    request: Request,
    project_id: int,
    run_id: int,
    baseline_run_id: Optional[int] = None,
    level: Optional[str] = None,
    db: Session = Depends(get_db),
):
    """Compare node catalogue between this run and a reference run."""
    run = get_run(db, project_id=project_id, run_id=run_id)
    if not run:
        return JSONResponse({"error": "Not found"}, status_code=404)

    ref_id = baseline_run_id or run.baseline_run_id
    if not ref_id:
        baseline = get_baseline_run(db, project_id=project_id)
        ref_id = baseline.id if baseline else None
    if not ref_id:
        return JSONResponse({"error": "No reference run available"}, status_code=400)

    delta = compute_node_deltas(
        db, project_id=project_id,
        run_a_id=ref_id, run_b_id=run_id, level=level,
    )
    return JSONResponse({"data": delta, "reference_run_id": ref_id})


@router.get("/{run_id}/delta/scores")
def runs_delta_scores(
    request: Request,
    project_id: int,
    run_id: int,
    baseline_run_id: Optional[int] = None,
    matrix_type: Optional[str] = None,
    db: Session = Depends(get_db),
):
    """Return changed/new/removed score cells vs reference run."""
    run = get_run(db, project_id=project_id, run_id=run_id)
    if not run:
        return JSONResponse({"error": "Not found"}, status_code=404)

    ref_id = baseline_run_id or run.baseline_run_id
    if not ref_id:
        baseline = get_baseline_run(db, project_id=project_id)
        ref_id = baseline.id if baseline else None
    if not ref_id:
        return JSONResponse({"error": "No reference run available"}, status_code=400)

    delta = get_score_delta(
        db, project_id=project_id,
        run_a_id=ref_id, run_b_id=run_id, matrix_type=matrix_type,
    )
    return JSONResponse({"data": delta, "reference_run_id": ref_id})


# ── Assign active run to nodes / signals ──────────────────────────────────────

@router.post("/{run_id}/assign")
async def runs_assign(
    request: Request,
    project_id: int,
    run_id: int,
    db: Session = Depends(get_db),
    current_user = Depends(require_api_user),
):
    """
    Assign this CollectionRun to all unassigned nodes and signals of the project.
    Useful after creating a new run to backfill freshly added items.
    """
    run = get_run(db, project_id=project_id, run_id=run_id)
    if not run:
        return JSONResponse({"error": "Not found"}, status_code=404)

    node_count = db.query(ProjectNode).filter(
        ProjectNode.project_id == project_id,
        ProjectNode.collection_run_id == None,
    ).update({
        "collection_run_id": run_id,
        "period_label": run.period_label,
        "temporal_status": "new",
    })
    signal_count = db.query(Signal).filter(
        Signal.project_id == project_id,
        Signal.collection_run_id == None,
    ).update({
        "collection_run_id": run_id,
        "period_label": run.period_label,
    })
    run_count = db.query(AnalysisRun).filter(
        AnalysisRun.project_id == project_id,
        AnalysisRun.collection_run_id == None,
    ).update({"collection_run_id": run_id})

    db.commit()
    return JSONResponse({
        "ok": True,
        "nodes_assigned":   node_count,
        "signals_assigned": signal_count,
        "runs_assigned":    run_count,
    })
