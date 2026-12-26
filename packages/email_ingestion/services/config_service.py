"""
config_service — CRUD for system config, project config, and permissions.

System config  (singleton):  connector, schedule, global limits, enabled projects
Project config (per project): routing rules, storage prefs, notifications
Permissions    (per user):    view_log, trigger_run, configure
"""
from core.timeutil import utcnow
import json
import secrets
from typing import Optional

from sqlalchemy.orm import Session

from packages.email_ingestion.models import (
    EmailIngestionSystemConfig,
    EmailIngestionProjectConfig,
    EmailIngestionPermission,
)


# ══════════════════════════════════════════════════════════════════════════════
# System config (singleton, id=1)
# ══════════════════════════════════════════════════════════════════════════════

def get_system_config(db: Session) -> EmailIngestionSystemConfig:
    """Return or create the singleton EmailIngestionSystemConfig row."""
    cfg = db.query(EmailIngestionSystemConfig).filter(
        EmailIngestionSystemConfig.id == 1
    ).first()
    if not cfg:
        cfg = EmailIngestionSystemConfig(id=1)
        db.add(cfg)
        db.commit()
        db.refresh(cfg)
    return cfg


def upsert_system_config(
    db: Session,
    *,
    connector_type:        str  = "imap",
    imap_host:             str  = "",
    imap_port:             int  = 993,
    imap_user:             str  = "",
    imap_password:         str  = "",
    imap_folder:           str  = "INBOX",
    poll_schedule_minutes: int  = 15,
    max_attachment_mb:     int  = 25,
    allowed_filetypes:     list = None,
) -> EmailIngestionSystemConfig:
    """Create or update the global email ingestion system configuration."""
    cfg = get_system_config(db)
    cfg.connector_type        = connector_type
    cfg.imap_host             = imap_host
    cfg.imap_port             = imap_port
    cfg.imap_user             = imap_user
    cfg.imap_folder           = imap_folder
    cfg.poll_schedule_minutes = poll_schedule_minutes
    cfg.max_attachment_mb     = max_attachment_mb
    cfg.allowed_filetypes     = json.dumps(
        allowed_filetypes or ["pdf", "docx", "xlsx", "pptx", "txt", "csv"]
    )
    cfg.last_saved = utcnow()
    if imap_password:
        cfg.imap_password = imap_password
    db.commit()
    db.refresh(cfg)
    return cfg


def enable_project(db: Session, project_id: int) -> EmailIngestionSystemConfig:
    """Enable email ingestion for a specific project."""
    cfg = get_system_config(db)
    ids = cfg.enabled_project_ids_list
    if project_id not in ids:
        ids.append(project_id)
        cfg.enabled_project_ids = json.dumps(ids)
        cfg.last_saved = utcnow()
        db.commit()
        db.refresh(cfg)
    return cfg


def disable_project(db: Session, project_id: int) -> EmailIngestionSystemConfig:
    """Disable email ingestion for a specific project."""
    cfg = get_system_config(db)
    ids = [i for i in cfg.enabled_project_ids_list if i != project_id]
    cfg.enabled_project_ids = json.dumps(ids)
    cfg.last_saved = utcnow()
    db.commit()
    db.refresh(cfg)
    return cfg


def is_project_enabled(db: Session, project_id: int) -> bool:
    """Return True if email ingestion is active for the given project."""
    return get_system_config(db).is_project_enabled(project_id)


# ══════════════════════════════════════════════════════════════════════════════
# Project config
# ══════════════════════════════════════════════════════════════════════════════

def get_project_config(db: Session, project_id: int) -> Optional[EmailIngestionProjectConfig]:
    """Return or create the email ingestion config for a project."""
    return db.query(EmailIngestionProjectConfig).filter(
        EmailIngestionProjectConfig.project_id == project_id
    ).first()


def upsert_project_config(
    db: Session,
    project_id: int,
    *,
    routing_mode:      str  = "all",
    subject_prefix:    str  = "",
    allowed_senders:   list = None,
    blocked_senders:   list = None,
    allowed_filetypes: list = None,
    store_attachments: bool = True,
    store_email_body:  bool = False,
    store_thread:      bool = False,
    extract_metadata:  bool = True,
    ai_analysis:       bool = False,
    notify_ingest:     bool = True,
    digest:            str  = "none",
) -> EmailIngestionProjectConfig:
    existing = get_project_config(db, project_id)
    if existing is None:
        cfg = EmailIngestionProjectConfig(project_id=project_id)
        cfg.generated_address = generate_inbox_address(project_id)
        tok, _sec = generate_webhook_credentials()
        cfg.webhook_url = f"/api/v1/projects/{project_id}/email-ingestion/webhook/{tok}"
        db.add(cfg)
    else:
        cfg = existing

    cfg.routing_mode      = routing_mode
    cfg.subject_prefix    = subject_prefix
    cfg.allowed_senders   = json.dumps(allowed_senders   or [])
    cfg.blocked_senders   = json.dumps(blocked_senders   or [])
    cfg.allowed_filetypes = json.dumps(allowed_filetypes or [])
    cfg.store_attachments = store_attachments
    cfg.store_email_body  = store_email_body
    cfg.store_thread      = store_thread
    cfg.extract_metadata  = extract_metadata
    cfg.ai_analysis       = ai_analysis
    cfg.notify_ingest     = notify_ingest
    cfg.digest            = digest
    cfg.last_saved        = utcnow()
    db.commit()
    db.refresh(cfg)
    return cfg


def delete_project_config(db: Session, project_id: int) -> bool:
    cfg = get_project_config(db, project_id)
    if not cfg:
        return False
    db.delete(cfg)
    db.commit()
    return True


def mark_poll_timestamp(db: Session, project_id: int) -> None:
    cfg = get_project_config(db, project_id)
    if cfg:
        cfg.last_poll_at = utcnow()
        db.commit()


# ══════════════════════════════════════════════════════════════════════════════
# Permissions
# ══════════════════════════════════════════════════════════════════════════════

def get_permission(db: Session, project_id: int, user_id: int) -> Optional[EmailIngestionPermission]:
    return db.query(EmailIngestionPermission).filter(
        EmailIngestionPermission.project_id == project_id,
        EmailIngestionPermission.user_id    == user_id,
    ).first()


def get_project_permissions(db: Session, project_id: int) -> list:
    return (
        db.query(EmailIngestionPermission)
        .filter(EmailIngestionPermission.project_id == project_id)
        .all()
    )


def upsert_permission(
    db: Session,
    project_id:      int,
    user_id:         int,
    *,
    can_view_log:    bool = True,
    can_trigger_run: bool = False,
    can_configure:   bool = False,
    granted_by:      int  = None,
) -> EmailIngestionPermission:
    perm = get_permission(db, project_id, user_id)
    if perm is None:
        perm = EmailIngestionPermission(
            project_id=project_id,
            user_id=user_id,
            granted_by=granted_by,
            granted_at=utcnow(),
        )
        db.add(perm)
    perm.can_view_log    = can_view_log
    perm.can_trigger_run = can_trigger_run
    perm.can_configure   = can_configure
    if granted_by:
        perm.granted_by = granted_by
    db.commit()
    db.refresh(perm)
    return perm


def delete_permission(db: Session, project_id: int, user_id: int) -> bool:
    perm = get_permission(db, project_id, user_id)
    if not perm:
        return False
    db.delete(perm)
    db.commit()
    return True


def user_can(db: Session, project_id: int, user_id: int, flag: str) -> bool:
    """
    flag: 'view_log' | 'trigger_run' | 'configure'
    Global admins and project admins bypass the permissions table (for every flag: a project admin who could
    configure the ingestion could not see what it received).
    """
    from core.models import User, ProjectMember

    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        return False
    if getattr(user, "role", "") == "admin":
        return True
    if flag in ("configure", "view_log", "trigger_run"):
        member = db.query(ProjectMember).filter(
            ProjectMember.project_id == project_id,
            ProjectMember.user_id    == user_id,
            ProjectMember.role       == "admin",
        ).first()
        if member:
            return True
    perm = get_permission(db, project_id, user_id)
    if not perm:
        return False
    return {"view_log": perm.can_view_log,
            "trigger_run": perm.can_trigger_run,
            "configure": perm.can_configure}.get(flag, False)


# ══════════════════════════════════════════════════════════════════════════════
# Generators
# ══════════════════════════════════════════════════════════════════════════════

def generate_inbox_address(project_id: int) -> str:
    return f"strada-project-{project_id}@ingest.strada.app"


def generate_webhook_credentials() -> tuple:
    return secrets.token_urlsafe(24), secrets.token_hex(32)
