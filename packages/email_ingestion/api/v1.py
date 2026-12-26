"""
Email Ingestion REST API v1.

system_router : /api/v1/email-ingestion          (system admin only)
router        : /api/v1/projects/{id}/email-ingestion  (role-gated per project)
"""
import logging
from typing import Optional

from fastapi import APIRouter, HTTPException, Query, Request, Path
from fastapi.responses import JSONResponse
from fastapi import Depends
from sqlalchemy.orm import Session

from core.database import get_db
from core.auth import get_current_user
from packages.email_ingestion.models import EmailIngestionLog
from packages.email_ingestion.services import config_service, ingestion_service
from packages.email_ingestion.services.connector import imap_connector
from core.uploads import read_upload

logger = logging.getLogger("strada.email_ingestion.api")
from .schemas import SystemConfigUpdate, ProjectConfigUpsert, PermissionSet
from starlette.concurrency import run_in_threadpool  # slow sync work off the event loop

system_router = APIRouter(
    prefix="/api/v1/email-ingestion",
    tags=["email-ingestion-system"],
)
router = APIRouter(
    prefix="/api/v1/projects/{project_id}/email-ingestion",
    tags=["email-ingestion-project"],
)


# ── Auth helpers ──────────────────────────────────────────────────────────────

def _require_admin(user):
    if not user or getattr(user, "role", "") != "admin":
        raise HTTPException(403, detail="Admin role required")


def _require_can(db, project_id, user, flag):
    if not user:
        raise HTTPException(401)
    if not config_service.user_can(db, project_id, user.id, flag):
        raise HTTPException(403, detail=f"Permission denied: {flag}")


# ══════════════════════════════════════════════════════════════════════════════
# System config (admin only)
# ══════════════════════════════════════════════════════════════════════════════

@system_router.get("/config")
def api_get_system_config(
    request: Request,
    db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    _require_admin(user)
    cfg = config_service.get_system_config(db)
    return {"data": cfg.to_dict()}


@system_router.put("/config")
async def api_update_system_config(
    request: Request,
    body: SystemConfigUpdate,
    db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    _require_admin(user)
    cfg = config_service.upsert_system_config(
        db,
        connector_type        = body.connector_type,
        imap_host             = body.imap_host,
        imap_port             = body.imap_port,
        imap_user             = body.imap_user,
        imap_password         = body.imap_password,
        imap_folder           = body.imap_folder,
        poll_schedule_minutes = body.poll_schedule_minutes,
        max_attachment_mb     = body.max_attachment_mb,
        allowed_filetypes     = body.allowed_filetypes,
    )
    return {"data": cfg.to_dict(), "meta": {"saved": True}}


@system_router.post("/projects/{project_id}/enable")
def api_enable_project(
    request: Request,
    project_id: int = Path(...),
    db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    _require_admin(user)
    config_service.enable_project(db, project_id)
    return {"meta": {"enabled": True, "project_id": project_id}}


@system_router.post("/projects/{project_id}/disable")
def api_disable_project(
    request: Request,
    project_id: int = Path(...),
    db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    _require_admin(user)
    config_service.disable_project(db, project_id)
    return {"meta": {"enabled": False, "project_id": project_id}}


@system_router.post("/test-connection")
def api_test_system_connection(
    request: Request,
    db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    _require_admin(user)
    sys_cfg = config_service.get_system_config(db)
    if sys_cfg.connector_type != "imap":
        return {"ok": False, "message": "test-connection only supports IMAP"}
    ok, message = imap_connector.test_connection(sys_cfg)
    return {"ok": ok, "message": message}


# ══════════════════════════════════════════════════════════════════════════════
# Project config (project admin / can_configure)
# ══════════════════════════════════════════════════════════════════════════════

@router.get("/config")
def api_get_project_config(
    request: Request,
    project_id: int = Path(...),
    db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    _require_can(db, project_id, user, "configure")
    cfg = config_service.get_project_config(db, project_id)
    if not cfg:
        return JSONResponse({"data": None}, status_code=200)
    return {"data": cfg.to_dict()}


@router.put("/config")
async def api_upsert_project_config(
    request: Request,
    body: ProjectConfigUpsert,
    project_id: int = Path(...),
    db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    _require_can(db, project_id, user, "configure")
    cfg = config_service.upsert_project_config(
        db, project_id,
        routing_mode      = body.routing_mode,
        subject_prefix    = body.subject_prefix,
        allowed_senders   = body.allowed_senders,
        blocked_senders   = body.blocked_senders,
        allowed_filetypes = body.allowed_filetypes,
        store_attachments = body.store_attachments,
        store_email_body  = body.store_email_body,
        store_thread      = body.store_thread,
        extract_metadata  = body.extract_metadata,
        ai_analysis       = body.ai_analysis,
        notify_ingest     = body.notify_ingest,
        digest            = body.digest,
    )
    return {"data": cfg.to_dict(), "meta": {"saved": True}}


# ── Permissions ───────────────────────────────────────────────────────────────

@router.get("/permissions")
def api_list_permissions(
    request: Request,
    project_id: int = Path(...),
    db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    _require_can(db, project_id, user, "configure")
    perms = config_service.get_project_permissions(db, project_id)
    return {"data": [p.to_dict() for p in perms]}


@router.put("/permissions/{user_id}")
async def api_set_permission(
    request: Request,
    body: PermissionSet,
    project_id: int = Path(...),
    user_id:    int = Path(...),
    db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    _require_can(db, project_id, user, "configure")
    perm = config_service.upsert_permission(
        db, project_id, user_id,
        can_view_log    = body.can_view_log,
        can_trigger_run = body.can_trigger_run,
        can_configure   = body.can_configure,
        granted_by      = user.id,
    )
    return {"data": perm.to_dict()}


@router.delete("/permissions/{user_id}")
def api_revoke_permission(
    request: Request,
    project_id: int = Path(...),
    user_id:    int = Path(...),
    db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    _require_can(db, project_id, user, "configure")
    deleted = config_service.delete_permission(db, project_id, user_id)
    if not deleted:
        raise HTTPException(404, detail="Permission not found")
    return {"meta": {"deleted": True}}


# ── Log (can_view_log) ────────────────────────────────────────────────────────

@router.get("/log")
def api_list_log(
    request: Request,
    project_id: int = Path(...),
    status: Optional[str] = Query(None),
    limit:  int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    _require_can(db, project_id, user, "view_log")
    q = db.query(EmailIngestionLog).filter(EmailIngestionLog.project_id == project_id)
    if status:
        q = q.filter(EmailIngestionLog.status == status)
    total   = q.count()
    entries = q.order_by(EmailIngestionLog.received_at.desc()).offset(offset).limit(limit).all()
    return {
        "data": [e.to_dict() for e in entries],
        "meta": {"total": total, "limit": limit, "offset": offset},
    }


@router.get("/log/{entry_id}")
def api_get_log_entry(
    request: Request,
    project_id: int = Path(...),
    entry_id:   int = Path(...),
    db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    _require_can(db, project_id, user, "view_log")
    entry = db.query(EmailIngestionLog).filter(
        EmailIngestionLog.id         == entry_id,
        EmailIngestionLog.project_id == project_id,
    ).first()
    if not entry:
        raise HTTPException(404, detail="Log entry not found")
    data = entry.to_dict()
    data["body_text"] = entry.body_text
    return {"data": data}


# ── Manual run (can_trigger_run) ──────────────────────────────────────────────

@router.post("/run")
def api_trigger_run(
    request: Request,
    project_id: int = Path(...),
    db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    _require_can(db, project_id, user, "trigger_run")
    if not config_service.is_project_enabled(db, project_id):
        raise HTTPException(403, detail="Email ingestion not enabled for this project")
    result = ingestion_service.run_project(db, project_id)
    return {
        "data": {
            "emails_fetched":  result.emails_fetched,
            "emails_stored":   result.emails_stored,
            "emails_partial":  result.emails_partial,
            "emails_skipped":  result.emails_skipped,
            "emails_error":    result.emails_error,
            "log_ids":         result.log_ids,
        },
        "errors": result.errors,
    }


# ── Inbound webhook (public, token + HMAC) ────────────────────────────────────

@router.post("/webhook/{token}")
async def api_inbound_webhook(
    request:    Request,
    project_id: int = Path(...),
    token:      str = Path(...),
    db: Session = Depends(get_db),
):
    from packages.email_ingestion.services.connector import webhook_connector

    sys_cfg  = config_service.get_system_config(db)
    proj_cfg = config_service.get_project_config(db, project_id)

    if not proj_cfg or not config_service.is_project_enabled(db, project_id):
        raise HTTPException(404, detail="Ingestion not enabled for this project")

    if not (proj_cfg.webhook_url or "").endswith(f"/{token}"):
        raise HTTPException(403, detail="Invalid webhook token")

    form = await request.form()
    form_dict  = {k: v for k, v in form.items() if isinstance(v, str)}
    files_dict = {}
    for k, v in form.items():
        if hasattr(v, "filename") and v.filename:
            files_dict[v.filename] = await read_upload(v)

    if sys_cfg.webhook_secret:
        ts  = form_dict.get("timestamp", "")
        tok = form_dict.get("token", "")
        sig = form_dict.get("signature", "")
        # An unsigned message is refused like a wrongly signed one: leaving the signature out must not be a way in.
        if not (ts and tok and sig) or not webhook_connector.verify_signature(
            secret=sys_cfg.webhook_secret, timestamp=ts, token=tok, signature=sig
        ):
            raise HTTPException(403, detail="Missing or invalid signature")

    raw_bytes = webhook_connector.reconstruct_raw_email(form_dict, files_dict)
    entry = (await run_in_threadpool(lambda: ingestion_service.process_raw_email(db, sys_cfg, proj_cfg, raw_bytes)))
    return {"ok": True, "log_id": entry.id, "status": entry.status}
