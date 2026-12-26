"""
packages/stakeholders/api/v1.py — Stakeholder REST API (v0.23)

Mounted at: /api/v1/projects/{project_id}/stakeholders
Registered in api/main.py alongside other package routers.
"""

import logging

from fastapi import APIRouter, Depends, Request, UploadFile, File, Form
from fastapi.responses import JSONResponse, Response
from sqlalchemy.orm import Session
from packages.core.auth.api_deps import require_api_user

from core.database import get_db
from core.auth import get_current_user
from core.models import CitizenshipRaci

from packages.stakeholders.services.stakeholder_crud_service import (
    get_stakeholder, create_stakeholder,
    update_stakeholder, delete_stakeholder, to_dict,
)
from packages.stakeholders.services.excel_import_service import (
    import_stakeholders, generate_template_bytes,
)
from packages.stakeholders.services.ldap_service import (
    test_connection, sync_stakeholders,
)
from starlette.concurrency import run_in_threadpool  # slow sync work off the event loop
from core.uploads import read_upload

logger = logging.getLogger("strada.stakeholders.api")

router = APIRouter(
    prefix="/api/v1/projects/{project_id}/stakeholders",
    tags=["stakeholders"],
)


def _require_project(project_id: int, db: Session):
    from core.models import Project
    p = db.get(Project, project_id)
    if not p:
        raise ValueError(f"Project {project_id} not found")
    return p


# ── List / Create ─────────────────────────────────────────────────────────────

@router.post("")
async def stakeholders_create(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    _require_project(project_id, db)
    body = await request.json()
    if not str(body.get("full_name") or "").strip():
        return JSONResponse({"error": "full_name is required"}, status_code=400)
    try:
        sk = create_stakeholder(
            db,
            project_id   = project_id,
            created_by   = user.id if user else None,
            **{k: v for k, v in body.items()
               if k in {"full_name","job_title","data_role","department",
                        "parent_dept","email","phone","linkedin_url","notes","source"}},
        )
        db.commit()
        return JSONResponse({"data": to_dict(sk)}, status_code=201)
    except ValueError as e:
        db.rollback()
        return JSONResponse({"error": "Invalid request — check parameters"}, status_code=400)
    except Exception as e:
        db.rollback()
        logger.exception("stakeholders_create failed project=%d", project_id)
        return JSONResponse({"error": "Internal server error"}, status_code=500)


# ── Get / Update / Delete ─────────────────────────────────────────────────────

@router.get("/{stakeholder_id}")
def stakeholders_get(
    request: Request,
    project_id: int,
    stakeholder_id: int,
    db: Session = Depends(get_db),
):
    sk = get_stakeholder(db, project_id=project_id, stakeholder_id=stakeholder_id)
    if not sk:
        return JSONResponse({"error": "Not found"}, status_code=404)
    return JSONResponse({"data": to_dict(sk, include_raci=True)})


@router.patch("/{stakeholder_id}")
async def stakeholders_update(
    request: Request,
    project_id: int,
    stakeholder_id: int,
    db: Session = Depends(get_db),
    current_user = Depends(require_api_user),
):
    body = await request.json()
    sk = update_stakeholder(
        db,
        project_id=project_id,
        stakeholder_id=stakeholder_id,
        **body,
    )
    if not sk:
        return JSONResponse({"error": "Not found"}, status_code=404)
    db.commit()
    return JSONResponse({"data": to_dict(sk)})


@router.delete("/{stakeholder_id}")
def stakeholders_delete(
    request: Request,
    project_id: int,
    stakeholder_id: int,
    db: Session = Depends(get_db),
    current_user = Depends(require_api_user),
):
    try:
        ok = delete_stakeholder(db, project_id=project_id, stakeholder_id=stakeholder_id)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=409)
    if not ok:
        return JSONResponse({"error": "Not found"}, status_code=404)
    db.commit()
    return JSONResponse({"ok": True})


# ── RACI ──────────────────────────────────────────────────────────────────────

@router.post("/{stakeholder_id}/raci")
async def stakeholders_raci_set(
    request: Request,
    project_id: int,
    stakeholder_id: int,
    db: Session = Depends(get_db),
    current_user = Depends(require_api_user),
):
    body = await request.json()
    dc_node_id = str(body.get("dc_node_id") or "").strip()
    raci_value = body.get("raci_value", "—")
    if not dc_node_id:
        return JSONResponse({"error": "dc_node_id required"}, status_code=400)
    if raci_value not in ("R", "A", "C", "I", "—"):
        return JSONResponse({"error": "Invalid raci_value"}, status_code=400)

    sk = get_stakeholder(db, project_id=project_id, stakeholder_id=stakeholder_id)
    if not sk:
        return JSONResponse({"error": "Stakeholder not found"}, status_code=404)

    entry = db.query(CitizenshipRaci).filter(
        CitizenshipRaci.stakeholder_id == stakeholder_id,
        CitizenshipRaci.dc_node_id == dc_node_id,
    ).first()
    if entry:
        entry.raci_value = raci_value
    else:
        db.add(CitizenshipRaci(
            stakeholder_id=stakeholder_id,
            dc_node_id=dc_node_id,
            raci_value=raci_value,
        ))
    db.commit()
    return JSONResponse({"ok": True, "raci_value": raci_value})


# ── Excel import ──────────────────────────────────────────────────────────────

@router.get("/import/template")
def stakeholders_excel_template(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
):
    """Download the Excel import template."""
    try:
        xlsx_bytes = generate_template_bytes()
    except Exception as e:
        logger.exception("stakeholders template generation failed project=%d: %s", project_id, e)
        return JSONResponse({"error": "The template could not be generated"}, status_code=500)
    return Response(
        content=xlsx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename=stakeholders_template.xlsx"},
    )


@router.post("/import/excel")
async def stakeholders_import_excel(
    request: Request,
    project_id: int,
    file: UploadFile = File(...),
    dry_run: bool = Form(False),
    db: Session = Depends(get_db),
):
    """Upload and import an Excel/CSV file of stakeholders."""
    user = get_current_user(request, db)
    _require_project(project_id, db)

    file_bytes = await read_upload(file)
    if len(file_bytes) > 5 * 1024 * 1024:   # 5 MB limit
        return JSONResponse({"error": "File too large (max 5 MB)"}, status_code=400)

    try:
        result = (await run_in_threadpool(lambda: import_stakeholders(
            db,
            project_id=project_id,
            file_bytes=file_bytes,
            filename=file.filename or "import.xlsx",
            created_by=user.id if user else None,
            dry_run=dry_run,
        )))
    except Exception:
        logger.exception("stakeholders_import_excel failed project=%d", project_id)
        return JSONResponse({"error": "Import failed — check file format"}, status_code=500)

    status = 200 if not result.get("errors") else 207
    return JSONResponse(result, status_code=status)


# ── LDAP ──────────────────────────────────────────────────────────────────────

@router.post("/ldap/test")
async def stakeholders_ldap_test(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
    current_user = Depends(require_api_user),
):
    """Test LDAP connectivity with provided config."""
    body = await request.json()
    config = body.get("config", body)
    result = test_connection(config)
    status = 200 if result.get("ok") else 400
    return JSONResponse(result, status_code=status)


@router.post("/ldap/sync")
async def stakeholders_ldap_sync(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
):
    """Run a full LDAP sync for the project."""
    user = get_current_user(request, db)
    _require_project(project_id, db)
    body = await request.json()
    config = body.get("config", body)
    dry_run = bool(body.get("dry_run", False))

    try:
        result = sync_stakeholders(
            db,
            project_id=project_id,
            config=config,
            created_by=user.id if user else None,
            dry_run=dry_run,
        )
    except Exception:
        logger.exception("ldap_sync failed project=%d", project_id)
        return JSONResponse({"ok": False, "error": "LDAP sync failed — check server logs"}, status_code=500)

    status = 200 if result.get("ok") else 400
    return JSONResponse(result, status_code=status)
