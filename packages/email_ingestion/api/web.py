"""
Email Ingestion — Jinja2 web routes.

/admin/settings/email-ingestion              GET/POST  system admin
/projects/{id}/settings/email-ingestion      GET/POST  admin projet
/projects/{id}/email-ingestion               GET       utilisateurs
"""
import logging
from typing import Optional

from fastapi import APIRouter, Depends, Form, HTTPException, Path, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from core.database import get_db
from core.auth import get_current_user
from core.models import Project, User, ProjectMember
from packages.email_ingestion.models import EmailIngestionLog
from packages.email_ingestion.services import config_service

logger    = logging.getLogger("strada.email_ingestion.web")
router    = APIRouter()
LOG_LIMIT = 50


# ── Helpers ───────────────────────────────────────────────────────────────────

def _get_project(db, project_id: int) -> Project:
    p = db.query(Project).filter(Project.id == project_id).first()
    if not p:
        raise HTTPException(404, detail="Project not found")
    return p


def _get_log(db, project_id: int) -> list:
    return (
        db.query(EmailIngestionLog)
        .filter(EmailIngestionLog.project_id == project_id)
        .order_by(EmailIngestionLog.received_at.desc())
        .limit(LOG_LIMIT).all()
    )


def _split_tags(raw: str) -> list:
    return [x.strip() for x in raw.split(",") if x.strip()]


def _require_admin(user):
    if not user or getattr(user, "role", "") != "admin":
        raise HTTPException(403, detail="Admin role required")


# ══════════════════════════════════════════════════════════════════════════════
# 1. System admin  /admin/settings/email-ingestion
# ══════════════════════════════════════════════════════════════════════════════

@router.get("/admin/settings/email-ingestion", response_class=RedirectResponse)
def admin_system_settings_redirect(request: Request):
    return RedirectResponse("/admin/settings?tab=email", status_code=302)


def _int(value, default: int) -> int:
    value = str(value or "").strip()
    return int(value) if value.isdigit() else default


@router.post("/admin/settings/email-ingestion", response_class=RedirectResponse)
def save_admin_system_settings(
    request:               Request,
    db: Session = Depends(get_db),
    connector_type:        str = Form("imap"),
    imap_host:             str = Form(""),
    imap_port:             str = Form("993"),
    imap_user:             str = Form(""),
    imap_password:         str = Form(""),
    imap_folder:           str = Form("INBOX"),
    poll_schedule_minutes: str = Form("15"),
    max_attachment_mb:     str = Form("25"),
    allowed_filetypes:     str = Form("pdf,docx,xlsx,pptx,txt,csv"),
    enabled_project_ids:   str = Form(""),
):
    """Numbers arrive as text: an empty field (no IMAP server yet, only projects to enable) keeps its default
    instead of failing the whole form with a validation error."""
    user = get_current_user(request, db)
    _require_admin(user)

    config_service.upsert_system_config(
        db,
        connector_type        = connector_type,
        imap_host             = imap_host,
        imap_port             = _int(imap_port, 993),
        imap_user             = imap_user,
        imap_password         = imap_password,
        imap_folder           = imap_folder,
        poll_schedule_minutes = _int(poll_schedule_minutes, 15),
        max_attachment_mb     = _int(max_attachment_mb, 25),
        allowed_filetypes     = _split_tags(allowed_filetypes),
    )
    # Sync enabled projects
    requested = set(int(x) for x in _split_tags(enabled_project_ids) if x.isdigit())
    sys_cfg   = config_service.get_system_config(db)
    current   = set(sys_cfg.enabled_project_ids_list)
    for pid in requested - current:
        config_service.enable_project(db, pid)
    for pid in current - requested:
        config_service.disable_project(db, pid)

    return RedirectResponse("/admin/settings?tab=email&msg=saved", status_code=303)


# ── OAuth stubs (admin) ───────────────────────────────────────────────────────

@router.get("/admin/settings/email-ingestion/gmail/auth", response_class=RedirectResponse)
def gmail_auth(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    _require_admin(user)
    return RedirectResponse("/admin/settings?tab=email&msg=gmail_not_configured", 302)


@router.get("/admin/settings/email-ingestion/gmail/disconnect", response_class=RedirectResponse)
def gmail_disconnect(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    _require_admin(user)
    cfg = config_service.get_system_config(db)
    cfg.gmail_connected = False
    cfg.gmail_account   = None
    cfg.gmail_token     = None
    db.commit()
    return RedirectResponse("/admin/settings?tab=email&msg=gmail_disconnected", 302)


@router.get("/admin/settings/email-ingestion/outlook/auth", response_class=RedirectResponse)
def outlook_auth(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    _require_admin(user)
    return RedirectResponse("/admin/settings?tab=email&msg=outlook_not_configured", 302)


@router.get("/admin/settings/email-ingestion/outlook/disconnect", response_class=RedirectResponse)
def outlook_disconnect(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    _require_admin(user)
    cfg = config_service.get_system_config(db)
    cfg.outlook_connected = False
    cfg.outlook_account   = None
    cfg.outlook_token     = None
    db.commit()
    return RedirectResponse("/admin/settings?tab=email&msg=outlook_disconnected", 302)


# ══════════════════════════════════════════════════════════════════════════════
# 2. Project settings  /projects/{id}/settings/email-ingestion
# ══════════════════════════════════════════════════════════════════════════════

@router.get("/projects/{project_id}/settings/email-ingestion", response_class=HTMLResponse)
def project_settings(
    request:    Request,
    project_id: int = Path(...),
    db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    if not user or not config_service.user_can(db, project_id, user.id, "configure"):
        raise HTTPException(403, detail="Configure permission required")

    project  = _get_project(db, project_id)
    sys_cfg  = config_service.get_system_config(db)
    proj_cfg = config_service.get_project_config(db, project_id)
    enabled  = config_service.is_project_enabled(db, project_id)
    perms    = config_service.get_project_permissions(db, project_id)
    members  = (
        db.query(ProjectMember, User)
        .join(User, ProjectMember.user_id == User.id)
        .filter(ProjectMember.project_id == project_id)
        .all()
    )
    return request.app.state.templates.TemplateResponse(request, "email_ingestion/project_settings.html", {
        "project":      project,
        "current_user": user,
        "user": user,
        "sys_cfg":      sys_cfg,
        "proj_cfg":     proj_cfg,
        "enabled":      enabled,
        "can_view_log": config_service.user_can(db, project_id, user.id, "view_log"),
        "perms":        {p.user_id: p for p in perms},
        "members":      members,
        "msg":          request.query_params.get("msg"),
    })


@router.post("/projects/{project_id}/settings/email-ingestion", response_class=RedirectResponse)
def save_project_settings(
    request:           Request,
    project_id:        int = Path(...),
    db: Session = Depends(get_db),
    routing_mode:      str           = Form("all"),
    subject_prefix:    str           = Form(""),
    allowed_senders:   str           = Form(""),
    blocked_senders:   str           = Form(""),
    allowed_filetypes: str           = Form(""),
    store_attachments: Optional[str] = Form(None),
    store_email_body:  Optional[str] = Form(None),
    store_thread:      Optional[str] = Form(None),
    extract_metadata:  Optional[str] = Form(None),
    ai_analysis:       Optional[str] = Form(None),
    notify_ingest:     Optional[str] = Form(None),
    digest:            str           = Form("none"),
):
    user = get_current_user(request, db)
    if not user or not config_service.user_can(db, project_id, user.id, "configure"):
        raise HTTPException(403)

    config_service.upsert_project_config(
        db, project_id,
        routing_mode      = routing_mode,
        subject_prefix    = subject_prefix,
        allowed_senders   = _split_tags(allowed_senders),
        blocked_senders   = _split_tags(blocked_senders),
        allowed_filetypes = _split_tags(allowed_filetypes),
        store_attachments = store_attachments is not None,
        store_email_body  = store_email_body  is not None,
        store_thread      = store_thread      is not None,
        extract_metadata  = extract_metadata  is not None,
        ai_analysis       = ai_analysis       is not None,
        notify_ingest     = notify_ingest     is not None,
        digest            = digest,
    )
    return RedirectResponse(
        f"/projects/{project_id}/settings/email-ingestion?msg=saved", status_code=303
    )


@router.post(
    "/projects/{project_id}/settings/email-ingestion/permissions/{user_id}",
    response_class=RedirectResponse,
)
def save_permission(
    request:         Request,
    project_id:      int = Path(...),
    user_id:         int = Path(...),
    db: Session = Depends(get_db),
    can_view_log:    Optional[str] = Form(None),
    can_trigger_run: Optional[str] = Form(None),
    can_configure:   Optional[str] = Form(None),
):
    user = get_current_user(request, db)
    if not user or not config_service.user_can(db, project_id, user.id, "configure"):
        raise HTTPException(403)
    config_service.upsert_permission(
        db, project_id, user_id,
        can_view_log    = can_view_log    is not None,
        can_trigger_run = can_trigger_run is not None,
        can_configure   = can_configure   is not None,
        granted_by      = user.id,
    )
    return RedirectResponse(
        f"/projects/{project_id}/settings/email-ingestion?msg=perms_saved", status_code=303
    )


@router.post(
    "/projects/{project_id}/settings/email-ingestion/permissions/{user_id}/delete",
    response_class=RedirectResponse,
)
def delete_permission(
    request:    Request,
    project_id: int = Path(...),
    user_id:    int = Path(...),
    db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    if not user or not config_service.user_can(db, project_id, user.id, "configure"):
        raise HTTPException(403)
    config_service.delete_permission(db, project_id, user_id)
    return RedirectResponse(
        f"/projects/{project_id}/settings/email-ingestion?msg=perms_saved", status_code=303
    )


# ══════════════════════════════════════════════════════════════════════════════
# 3. Project inbox  /projects/{id}/email-ingestion
# ══════════════════════════════════════════════════════════════════════════════

@router.get("/projects/{project_id}/email-ingestion", response_class=HTMLResponse)
def project_inbox(
    request:    Request,
    project_id: int = Path(...),
    db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    if not user or not config_service.user_can(db, project_id, user.id, "view_log"):
        raise HTTPException(403, detail="View log permission required")

    project    = _get_project(db, project_id)
    enabled    = config_service.is_project_enabled(db, project_id)
    proj_cfg   = config_service.get_project_config(db, project_id)
    can_run    = config_service.user_can(db, project_id, user.id, "trigger_run")
    can_config = config_service.user_can(db, project_id, user.id, "configure")

    return request.app.state.templates.TemplateResponse(request, "email_ingestion/project_inbox.html", {
        "project":      project,
        "current_user": user,
        "enabled":      enabled,
        "proj_cfg":     proj_cfg,
        "can_run":      can_run,
        "can_config":   can_config,
        "log_entries":  _get_log(db, project_id),
        "msg":          request.query_params.get("msg"),
    })
