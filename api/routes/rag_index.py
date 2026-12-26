"""
Routes for RAG index health: re-index recommendations and re-indexation jobs (admin only).

    GET  /api/v1/admin/rag-index/assessment[?model_id=...]   recommendation per project
    POST /api/v1/admin/rag-index/reindex                     start a background re-index
    GET  /api/v1/admin/rag-index/job                         progress of the running/last job
    GET  /api/v1/admin/model-pins                            models each project is pinned to
    POST /api/v1/admin/model-pins/{project_id}/unlock-llm    admin re-pin of a project's LLM

The assessment accepts a candidate ``model_id`` so the settings page can show what
switching to that model would require before the admin applies it.

POST uses the XHR convention of the settings page (``X-Requested-With: XMLHttpRequest``
via ``apiFetch``), which the CSRF middleware exempts — same as the maintenance actions.
"""

import logging

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from core.auth import get_current_user, log_action
from core.database import get_db
from core.errors import internal_error_ref

router = APIRouter(tags=["rag-index"])
logger = logging.getLogger("strada.rag.reindex")


def _admin_or_403(request: Request, db: Session):
    current = get_current_user(request, db)
    if not current or current.role != "admin":
        return None, JSONResponse({"ok": False, "error": "forbidden"}, status_code=403)
    return current, None


@router.get("/api/v1/admin/rag-index/assessment")
def rag_index_assessment(request: Request, model_id: str = "", db: Session = Depends(get_db)):
    """Re-index recommendation for every project, against the active (or a candidate) model."""
    current, denied = _admin_or_403(request, db)
    if denied:
        return denied

    from packages.documents.services import rag_index_service as ris
    try:
        data = ris.assess_all(db, target_model_id=model_id or None)
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    except Exception as exc:
        logger.exception("rag-index assessment failed")
        return JSONResponse({"ok": False, "error": internal_error_ref(exc)}, status_code=500)
    return JSONResponse({"ok": True, **data})


@router.post("/api/v1/admin/rag-index/reindex")
def rag_index_reindex(
    request: Request,
    scope: str = Form("required"),
    project_ids: str = Form(""),
    quality_check: str = Form(""),
    db: Session = Depends(get_db),
):
    """
    Start a background re-index with the ACTIVE model.

    scope: required | recommended | all | ids   (``ids`` uses the comma-separated ``project_ids``)
    quality_check: any truthy value ("1", "true", "on") also runs the RAG quality check per project.
    """
    current, denied = _admin_or_403(request, db)
    if denied:
        return denied

    from packages.documents.services import rag_index_service as ris

    try:
        wanted = [int(x) for x in project_ids.split(",") if x.strip()]
    except ValueError:
        return JSONResponse({"ok": False, "error": "project_ids must be integers"}, status_code=400)

    try:
        assessment = ris.assess_all(db)
        selected = ris.select_projects(assessment, scope, wanted)
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)

    if assessment["backend"] is None:
        return JSONResponse(
            {"ok": False, "error": "The RAG index is in memory (no ChromaDB or pgvector): nothing to re-index."},
            status_code=409,
        )
    if not selected:
        return JSONResponse({"ok": False, "error": "No project matches this selection."}, status_code=400)

    try:
        job = ris.start_reindex_job(
            db, selected,
            run_quality_check=quality_check.strip().lower() in ("1", "true", "on", "yes"),
            requested_by=current.id,
        )
    except ris.ReindexBusy as exc:
        return JSONResponse({"ok": False, "error": str(exc), "job": ris.get_job_state()}, status_code=409)

    log_action(
        db, current, "updated",
        f"Started RAG re-indexing ({scope}) for {len(selected)} project(s) with model {job['model_id']}",
        entity_type="settings", entity_id="rag.reindex",
    )
    db.commit()
    return JSONResponse({"ok": True, "job": job})


@router.get("/api/v1/admin/rag-index/job")
def rag_index_job(request: Request, db: Session = Depends(get_db)):
    """Progress of the running (or most recent) re-index job."""
    current, denied = _admin_or_403(request, db)
    if denied:
        return denied

    from packages.documents.services import rag_index_service as ris
    return JSONResponse({"ok": True, "job": ris.get_job_state()})


# ── Model pins (per-project embedding model + LLM) ────────────────────────────

@router.get("/api/v1/admin/model-pins")
def model_pins(request: Request, db: Session = Depends(get_db)):
    """Models every project is pinned to, and whether the active LLM still matches."""
    current, denied = _admin_or_403(request, db)
    if denied:
        return denied
    from packages.settings.services import model_pin_service as pins
    try:
        return JSONResponse({
            "ok": True,
            "current_llm": pins.current_llm(db),
            "projects": pins.describe_all(db),
        })
    except Exception as exc:
        logger.exception("model-pins listing failed")
        return JSONResponse({"ok": False, "error": internal_error_ref(exc)}, status_code=500)


@router.post("/api/v1/admin/model-pins/{project_id}/unlock-llm")
def model_pin_unlock_llm(
    request: Request,
    project_id: int,
    reason: str = Form(""),
    db: Session = Depends(get_db),
):
    """
    Re-pin a project's LLM to the one that is active now (reason required, audited).
    The embedding model cannot be unlocked: create a new project to use another one.
    """
    current, denied = _admin_or_403(request, db)
    if denied:
        return denied
    from packages.settings.services import model_pin_service as pins
    try:
        pin = pins.unlock_llm(db, project_id, user=current, reason=reason)
        db.commit()
    except ValueError as exc:
        db.rollback()
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    except LookupError as exc:
        db.rollback()
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=404)
    except Exception as exc:
        db.rollback()
        logger.exception("unlock-llm failed")
        return JSONResponse({"ok": False, "error": internal_error_ref(exc)}, status_code=500)
    return JSONResponse({"ok": True, "pin": pin})
