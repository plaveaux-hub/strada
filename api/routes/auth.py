"""Routes for authentication, user management, settings, and audit log viewing."""
from core.timeutil import utcnow

from core.models.users import slugify_project
import json
import logging
import os
import re
from datetime import timedelta

from fastapi import APIRouter, Depends, Request, Form, UploadFile, File
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from sqlalchemy.orm import Session
from sqlalchemy import text

from core.database import get_db
from core.api_helpers import get_api_key
from core.i18n import SUPPORTED_LANGUAGES
from core.models import User, AuditLog, AppSettings, USER_ROLES, get_setting, set_setting, Project, ProjectMember, PROJECT_MEMBER_ROLES
from core.auth import (
    hash_password, verify_password, needs_rehash,
    create_session, destroy_session,
    set_session_cookie, clear_session_cookie,
    get_current_user, log_action, SESSION_COOKIE,
    get_sidebar_context,
)
from starlette.concurrency import run_in_threadpool  # slow sync work off the event loop
from core.errors import internal_error_ref
from core.uploads import read_upload, BACKUP_LIMIT

router = APIRouter(tags=["auth"])
logger = logging.getLogger("strada.auth")


# ──────────────────────────────────────────────
# Brute-force protection — DB-backed (survives restarts)
# Max 10 failures per IP in a 15-minute window.
# ──────────────────────────────────────────────

LOGIN_MAX_ATTEMPTS = 10
LOGIN_WINDOW_SECS  = 900   # 15 minutes


def _get_client_ip(request: Request) -> str:
    """Peer address. X-Forwarded-For is read only behind a trusted reverse proxy
    (STRADA_TRUST_PROXY=1): otherwise any client could pick a new "address" for each
    password guess and never hit the login limit."""
    if os.environ.get("STRADA_TRUST_PROXY", "").lower() in ("1", "true"):
        forwarded = request.headers.get("X-Forwarded-For")
        if forwarded:
            return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


_DUMMY_HASH: list = []


def _equalise_timing(password: str) -> None:
    """Hash-check against a throw-away hash when the user name is unknown (REC-14)."""
    if not _DUMMY_HASH:
        _DUMMY_HASH.append(hash_password("strada-timing-equaliser"))
    verify_password(password or "", _DUMMY_HASH[0])


def _account_key(username: str) -> str:
    """Second throttle key: failures per account, whatever the address."""
    return "user:" + (username or "").strip().lower()[:80]


def _is_rate_limited(db: Session, ip: str) -> bool:
    """Return True if IP has exceeded the failure limit in the window."""
    cutoff = utcnow() - timedelta(seconds=LOGIN_WINDOW_SECS)
    try:
        row = db.execute(
            text("SELECT COUNT(*) FROM login_attempts WHERE ip_address=:ip AND attempted_at >= :cutoff"),
            {"ip": ip, "cutoff": cutoff}
        ).fetchone()
        return (row[0] if row else 0) >= LOGIN_MAX_ATTEMPTS
    except Exception as _e:
        logger.debug("_is_rate_limited: login_attempts table not ready: %s", _e)
        return False  # table may not exist yet on first boot


def _record_failed_attempt(db: Session, ip: str) -> None:
    """Persist a failed login attempt and prune old records."""
    try:
        cutoff = utcnow() - timedelta(seconds=LOGIN_WINDOW_SECS * 2)
        db.execute(
            text("DELETE FROM login_attempts WHERE attempted_at < :cutoff"),
            {"cutoff": cutoff}
        )
        db.execute(
            text("INSERT INTO login_attempts (ip_address) VALUES (:ip)"),
            {"ip": ip}
        )
        db.commit()
    except Exception as _e:
        logger.debug("_record_failed_attempt: %s", _e)
        db.rollback()


def _clear_attempts(db: Session, ip: str) -> None:
    """Remove all attempts for this IP on successful login."""
    try:
        db.execute(
            text("DELETE FROM login_attempts WHERE ip_address=:ip"),
            {"ip": ip}
        )
        db.commit()
    except Exception as _e:
        logger.debug("_clear_attempts: %s", _e)
        db.rollback()


# ──────────────────────────────────────────────
# Login / Logout
# ──────────────────────────────────────────────

@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    error = request.query_params.get("error", "")
    return request.app.state.templates.TemplateResponse(
        request, "auth/login.html", {"error": error})


@router.post("/login")
def login(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
    db: Session = Depends(get_db),
):
    ip = _get_client_ip(request)

    # ── Rate limit check (per address and per account) ──
    acct = _account_key(username)
    if _is_rate_limited(db, ip) or _is_rate_limited(db, acct):
        return RedirectResponse(url="/login?error=locked", status_code=303)

    user = db.query(User).filter(User.username == username).first()
    if user is None:
        _equalise_timing(password)            # same work as a real check: no user-name probing by timing
    if not user or not user.active or not verify_password(password, user.password_hash):
        _record_failed_attempt(db, ip)
        _record_failed_attempt(db, acct)
        if _is_rate_limited(db, ip) or _is_rate_limited(db, acct):
            url = "/login?error=locked"
        else:
            url = "/login?error=invalid"
        return RedirectResponse(url=url, status_code=303)

    # ── Successful login: clear rate limit + auto-upgrade hash ──
    _clear_attempts(db, ip)
    _clear_attempts(db, acct)
    if needs_rehash(user.password_hash):
        user.password_hash = hash_password(password)

    # ── Session fixation defence: invalidate any existing session ──
    old_token = request.cookies.get(SESSION_COOKIE)
    if old_token:
        destroy_session(old_token)

    token = create_session(user.id)
    log_action(db, user, "login", f"User '{user.display_name}' logged in")
    db.commit()

    response = RedirectResponse(url="/", status_code=303)
    set_session_cookie(response, token)
    return response


@router.get("/logout", response_class=HTMLResponse)
def logout_confirm(request: Request):
    """A link (or a third-party page) can no longer sign a user out: GET only asks (REC-14).
    The sign-out itself is a POST, checked by the CSRF middleware."""
    token = getattr(request.state, "csrf_token", "")
    import html as _html
    return HTMLResponse(
        "<!doctype html><html lang='en'><head><meta charset='utf-8'><title>Sign out — STRADA</title>"
        "<link rel='stylesheet' href='/static/css/style.css'></head><body style='display:flex;"
        "align-items:center;justify-content:center;min-height:100vh'>"
        "<form method='post' action='/logout' style='text-align:center'>"
        f"<input type='hidden' name='_csrf_token' value='{_html.escape(token, quote=True)}'>"
        "<p>Sign out of STRADA?</p><button type='submit' class='btn btn-primary'>Sign out</button> "
        "<a href='/' class='btn btn-secondary'>Cancel</a></form></body></html>")


@router.post("/logout")
def logout(request: Request, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if user:
        log_action(db, user, "logout", f"User '{user.display_name}' logged out")
        db.commit()

    token = request.cookies.get(SESSION_COOKIE)
    if token:
        destroy_session(token)

    response = RedirectResponse(url="/login", status_code=303)
    clear_session_cookie(response)
    return response


# ──────────────────────────────────────────────
# User Profile (current user)
# ──────────────────────────────────────────────

@router.get("/profile", response_class=HTMLResponse)
def profile_page(request: Request, db: Session = Depends(get_db)):
    """View current user's profile settings."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    
    from core.models import GLOSSARY_LANGUAGES
    return request.app.state.templates.TemplateResponse(
        request, "auth/profile.html", {
            "current_user": user,
            "languages": GLOSSARY_LANGUAGES,
        })


@router.post("/profile/update")
def update_profile(
    request: Request,
    display_name: str = Form(...),
    default_language: str = Form("en"),
    theme: str = Form("dark"),
    email: str = Form(""),
    phone_office: str = Form(""),
    phone_mobile: str = Form(""),
    db: Session = Depends(get_db),
):
    """Update current user's profile settings including contact info."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)

    user.display_name = display_name.strip()
    lang = default_language if default_language in ("en", "fr", "nl", "de", "es", "it", "pt") else "en"
    user.language      = lang
    user.default_language = lang
    user.theme         = theme if theme in ("dark", "light", "high-contrast", "blue", "green") else "dark"
    user.email         = email.strip() or None
    user.phone_office  = phone_office.strip() or None
    user.phone_mobile  = phone_mobile.strip() or None

    log_action(db, user, "updated", "Updated profile settings", entity_type="user", entity_id=str(user.id))
    db.commit()
    return RedirectResponse(url="/profile?saved=1", status_code=303)


@router.post("/profile/change-password")
def change_password(
    request: Request,
    current_password: str = Form(...),
    new_password: str = Form(...),
    db: Session = Depends(get_db),
):
    """Change current user's password."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    
    if not verify_password(current_password, user.password_hash):
        return RedirectResponse(url="/profile?error=wrong_password", status_code=303)
    from core.auth import BUILTIN_ADMIN_PASSWORD, MIN_PASSWORD_LENGTH
    if (len(new_password) < MIN_PASSWORD_LENGTH or new_password == current_password
            or new_password == BUILTIN_ADMIN_PASSWORD):
        return RedirectResponse(url="/profile?error=weak_password", status_code=303)

    user.password_hash = hash_password(new_password)
    user.must_change_password = False
    log_action(db, user, "updated", "Changed password", entity_type="user", entity_id=str(user.id))
    db.commit()
    from core.auth import SESSION_COOKIE, revoke_user_sessions
    revoke_user_sessions(user.id, keep_token=request.cookies.get(SESSION_COOKIE))
    
    return RedirectResponse(url="/profile?saved=1", status_code=303)


# ──────────────────────────────────────────────
# User administration (admin only)
# ──────────────────────────────────────────────

@router.get("/admin/users", response_class=HTMLResponse)
def list_users(request: Request, db: Session = Depends(get_db)):
    current = get_current_user(request, db)
    if not current or current.role != "admin":
        return RedirectResponse(url="/", status_code=303)

    users = db.query(User).order_by(User.created_at).all()
    return request.app.state.templates.TemplateResponse(
        request, "auth/users.html",
        {"current_user": current, "users": users, "roles": USER_ROLES, "languages": SUPPORTED_LANGUAGES})


@router.post("/admin/users/create")
def create_user(
    request: Request,
    username: str = Form(...),
    display_name: str = Form(...),
    password: str = Form(...),
    role: str = Form("analyst"),
    email: str = Form(""),
    phone_office: str = Form(""),
    phone_mobile: str = Form(""),
    language: str = Form("en"),
    db: Session = Depends(get_db),
):
    current = get_current_user(request, db)
    if not current or current.role != "admin":
        return RedirectResponse(url="/", status_code=303)

    existing = db.query(User).filter(User.username == username).first()
    if existing:
        return RedirectResponse(url="/admin/users?error=exists", status_code=303)

    _lang = language if language in SUPPORTED_LANGUAGES else "en"
    user = User(
        username=username,
        display_name=display_name,
        password_hash=hash_password(password),
        role=role if role in USER_ROLES else "analyst",
        active=True,
        email=email.strip() or None,
        phone_office=phone_office.strip() or None,
        phone_mobile=phone_mobile.strip() or None,
        language=_lang,
        default_language=_lang,
    )
    db.add(user)
    db.flush()

    log_action(db, current, "created", f"Created user '{display_name}' ({username}) with role '{role}'",
               entity_type="user", entity_id=str(user.id))
    db.commit()
    return RedirectResponse(url="/admin/users?created=1", status_code=303)


@router.post("/admin/users/{user_id}/edit")
def edit_user(
    request: Request,
    user_id: int,
    display_name: str = Form(...),
    role: str = Form("analyst"),
    active: str = Form("1"),
    email: str = Form(""),
    phone_office: str = Form(""),
    phone_mobile: str = Form(""),
    language: str = Form("en"),
    db: Session = Depends(get_db),
):
    """
    Admin: update any user's profile, contact info, and UI language.

    NOTE: this used to be two separate handlers registered on the exact same
    route (POST /admin/users/{user_id}/edit) — one handled name/role/active/
    contact fields, the other handled name/role/language. Only the first one
    was ever reachable (FastAPI/Starlette matches routes in registration
    order), so the language field silently had no effect even when present,
    and the corresponding form field for it didn't even exist in the
    template. Merged into a single handler covering every field.
    """
    current = get_current_user(request, db)
    if not current or current.role != "admin":
        return RedirectResponse(url="/", status_code=303)

    target = db.get(User, user_id)
    if not target:
        return RedirectResponse(url="/admin/users?error=not_found", status_code=303)

    target.display_name = display_name.strip()
    target.role         = role if role in USER_ROLES else target.role
    target.active       = (active == "1")
    target.email        = email.strip() or None
    target.phone_office = phone_office.strip() or None
    target.phone_mobile = phone_mobile.strip() or None
    if language in SUPPORTED_LANGUAGES:
        target.language         = language          # used by i18n middleware
        target.default_language = language           # kept in sync (deprecated field)

    log_action(db, current, "updated", f"Admin updated user '{target.username}'",
               entity_type="user", entity_id=str(user_id))
    db.commit()
    return RedirectResponse(url=f"/admin/users?saved={user_id}", status_code=303)


@router.post("/admin/users/{user_id}/toggle")
def toggle_user(request: Request, user_id: int, db: Session = Depends(get_db)):
    current = get_current_user(request, db)
    if not current or current.role != "admin":
        return RedirectResponse(url="/", status_code=303)

    user = db.get(User, user_id)
    if not user or user.id == current.id:  # Can't disable yourself
        return RedirectResponse(url="/admin/users", status_code=303)

    user.active = not user.active
    status = "activated" if user.active else "deactivated"
    if not user.active:
        from core.auth import revoke_user_sessions
        revoke_user_sessions(user.id)
    log_action(db, current, status,
               f"{status.capitalize()} user '{user.username}'",
               entity_type="user", entity_id=str(user.id))
    db.commit()
    return RedirectResponse(url="/admin/users", status_code=303)


@router.post("/admin/users/{user_id}/password")
def reset_password(
    request: Request,
    user_id: int,
    password: str = Form(...),
    db: Session = Depends(get_db),
):
    current = get_current_user(request, db)
    if not current or current.role != "admin":
        return RedirectResponse(url="/", status_code=303)

    user = db.get(User, user_id)
    if not user:
        return RedirectResponse(url="/admin/users", status_code=303)

    user.password_hash = hash_password(password)
    log_action(db, current, "updated",
               f"Reset password for user '{user.username}'",
               entity_type="user", entity_id=str(user.id))
    db.commit()
    from core.auth import revoke_user_sessions
    revoke_user_sessions(user.id)
    return RedirectResponse(url="/admin/users", status_code=303)


# ──────────────────────────────────────────────
# Audit Log viewer
# ──────────────────────────────────────────────

@router.get("/admin/audit", response_class=HTMLResponse)
def view_audit_log(request: Request, db: Session = Depends(get_db)):
    current = get_current_user(request, db)
    if not current or current.role != "admin":
        return RedirectResponse(url="/", status_code=303)

    max_entries = 5000
    logs = (
        db.query(AuditLog)
        .order_by(AuditLog.timestamp.desc())
        .limit(max_entries)
        .all()
    )

    user_map = {u.id: u for u in db.query(User).all()}

    # Collect distinct actions and entity types for filters
    action_types = sorted(set(l.action for l in logs if l.action))
    entity_types = sorted(set(l.entity_type for l in logs if l.entity_type))

    return request.app.state.templates.TemplateResponse(
        request, "auth/audit.html", {"current_user": current, "logs": logs, "user_map": user_map,
         "max_entries": max_entries, "action_types": action_types, "entity_types": entity_types})


@router.get("/projects/{project_id}/audit", response_class=HTMLResponse)
def view_project_audit(request: Request, project_id: int, db: Session = Depends(get_db)):
    current = get_current_user(request, db)
    if not current:
        return RedirectResponse(url="/login", status_code=303)

    project = db.get(Project, project_id)
    if not project:
        return HTMLResponse("Not found", status_code=404)

    max_entries = 5000
    logs = (
        db.query(AuditLog)
        .filter(AuditLog.project_id == project_id)
        .order_by(AuditLog.timestamp.desc())
        .limit(max_entries)
        .all()
    )

    user_map = {u.id: u for u in db.query(User).all()}
    action_types = sorted(set(l.action for l in logs if l.action))
    entity_types = sorted(set(l.entity_type for l in logs if l.entity_type))

    from core.auth import get_sidebar_context
    ctx = get_sidebar_context(db, project_id)
    ctx.update({"request": request, "current_user": current, "logs": logs, "user_map": user_map,
         "max_entries": max_entries,
         "action_types": action_types, "entity_types": entity_types})
    return request.app.state.templates.TemplateResponse(request, "auth/audit.html", ctx)


@router.post("/admin/audit/purge")
async def purge_audit(request: Request, db: Session = Depends(get_db)):
    """Export all current audit entries as CSV, then delete them."""
    current = get_current_user(request, db)
    if not current or current.role != "admin":
        return JSONResponse({"error": "Unauthorized"}, status_code=403)

    body = await request.json()
    from core.api_helpers import body_ids
    ids_to_delete = body_ids(body.get("ids"))

    if not ids_to_delete:
        return JSONResponse({"deleted": 0})

    deleted = 0
    for log_id in ids_to_delete:
        log = db.get(AuditLog, log_id)
        if log:
            from core.cascade import delete_object
            delete_object(db, log)
            deleted += 1

    if deleted > 0:
        log_action(db, current, "deleted", f"Purged {deleted} audit log entries after CSV export")
    db.commit()
    return JSONResponse({"deleted": deleted})


@router.post("/projects/{project_id}/audit/purge")
async def purge_project_audit(request: Request, project_id: int, db: Session = Depends(get_db)):
    """Purge exported audit entries for a project."""
    current = get_current_user(request, db)
    if not current or current.role != "admin":
        return JSONResponse({"error": "Unauthorized"}, status_code=403)

    body = await request.json()
    from core.api_helpers import body_ids
    ids_to_delete = body_ids(body.get("ids"))

    deleted = 0
    for log_id in ids_to_delete:
        log = db.get(AuditLog, log_id)
        if log and log.project_id == project_id:
            from core.cascade import delete_object
            delete_object(db, log)
            deleted += 1

    if deleted > 0:
        log_action(db, current, "deleted", f"Purged {deleted} audit log entries (project {project_id})",
                   project_id=project_id)
    db.commit()
    return JSONResponse({"deleted": deleted})


# ──────────────────────────────────────────────
# Admin Settings (API key, etc.)
# ──────────────────────────────────────────────

@router.get("/admin/settings", response_class=HTMLResponse)
def admin_settings(request: Request, db: Session = Depends(get_db)):
    current = get_current_user(request, db)
    if not current or current.role != "admin":
        return RedirectResponse(url="/", status_code=303)

    api_key = get_api_key(db)
    # Mask the key for display
    masked = api_key[:8] + "•" * max(0, len(api_key) - 12) + api_key[-4:] if len(api_key) > 12 else "Not configured"

    # Build version / about info
    from packages.core import __version__ as strada_version
    import platform
    module_stats = {
        "glossary": {"label": "Glossary", "endpoints": 11, "desc": "Business glossary with SKOS relations", "icon": "📖", "tag": "glossary-api"},
        "projects": {"label": "Projects", "endpoints": 8, "desc": "Project lifecycle & versioning", "icon": "📁", "tag": "projects-api"},
        "matrices": {"label": "Matrices", "endpoints": 10, "desc": "DOM scoring & node management", "icon": "📊", "tag": "matrices-api"},
        "settings": {"label": "Settings", "endpoints": 9, "desc": "App configuration & user profiles", "icon": "⚙️", "tag": "settings-api"},
        "documents": {"label": "Documents", "endpoints": 11, "desc": "Document store, analysis & evidence", "icon": "📄", "tag": "documents-api"},
        "import_wizard": {"label": "Import", "endpoints": 7, "desc": "Excel/CSV import wizard & rollback", "icon": "📥", "tag": "import-api"},
        "taxonomy": {"label": "Taxonomy", "endpoints": 8, "desc": "DOM capability hierarchy & activations", "icon": "🌳", "tag": "taxonomy-api"},
        "email_ingestion": {"label": "Email Ingestion", "endpoints": 12, "desc": "Per-project email capture pipeline", "icon": "✉", "tag": "email-ingestion-system"},
    }

    about_info = {
        "description": (
            "STRADA is a modular web application for strategic data management built on the "
            "Data Operating Model (DOM) framework. It enables organizations to assess, score, "
            "and visualize the alignment between business targets, critical capabilities, "
            "business processes, data capabilities, and their realizations."
        ),
        "highlights": [
            "4 scoring matrices (IMP, ICT, ICT, IDF) across 5 STRADA levels",
            "Business glossary with SKOS semantic relations and multilingual support",
            "DOM capability taxonomy with hybrid L2/L3 drill-down activation",
            "Project versioning (clone) with full deep copy and ID remapping",
            "Tenant-ready data model for future SaaS deployment",
            "REST API v1 with envelope format, pagination, and audit logging",
        ],
    }

    # System stats
    # (Project, User, AuditLog imported at module level)
    total_endpoints = sum(m["endpoints"] for m in module_stats.values())
    system_info = {
        "python": platform.python_version(),
        "os": f"{platform.system()} {platform.release()}",
        "projects": db.query(Project).count(),
        "users": db.query(User).filter(User.active == True).count(),
        "audit_entries": db.query(AuditLog).count(),
        "total_endpoints": total_endpoints,
    }

    # Load path settings
    path_keys = [
        "paths.document_upload_dir",
        "paths.project_export_dir",
        "paths.log_dir",
        "paths.log_archive_dir",
    ]
    path_settings = {k: get_setting(db, k, "") for k in path_keys}

    # Email ingestion system config
    from packages.email_ingestion.services.config_service import get_system_config as _get_ei_sys_cfg
    ei_sys_cfg = _get_ei_sys_cfg(db)
    all_projects = db.query(Project).filter(Project.archived == False).order_by(Project.name).all()
    active_tab = request.query_params.get("tab", "general")

    # SMTP / digest settings for notifications tab (Option D)
    smtp_keys = ["smtp_host", "smtp_port", "smtp_user", "smtp_from",
                 "smtp_tls", "digest_send_hour"]
    smtp_settings = {k: get_setting(db, k, "") for k in smtp_keys}
    smtp_settings["re_external_emails"] = get_setting(db, "re_external_emails", "true")

    # Embedding model catalogue for RAG settings card
    from packages.settings.services.embedding_service import (
        get_catalogue as _emb_catalogue,
        get_active_model_id as _emb_active,
    )
    embedding_catalogue  = _emb_catalogue()
    embedding_active_id  = _emb_active(db)

    # LLM backend settings (v0.46)
    llm_backend           = (get_setting(db, "llm.backend", "") or "").strip().lower()
    from core.pipeline._anthropic import BACKENDS, _get_backend_config, active_model
    llm_problem           = _get_backend_config(db).get("problem")
    anthropic_model       = get_setting(db, "llm.anthropic_model",       active_model({"backend": "anthropic"}))
    ollama_url            = get_setting(db, "llm.ollama_url",            "http://localhost:11434")
    ollama_model          = get_setting(db, "llm.ollama_model",          "mistral")
    ollama_timeout_factor = get_setting(db, "llm.ollama_timeout_factor", "3")

    # VOCAB-01: vocab YAML editor context
    from core.pipeline.vocab_loader import get_yaml_path, yaml_exists
    vocab_yaml_path    = get_yaml_path()
    vocab_yaml_exists  = yaml_exists()
    vocab_yaml_content = ""
    if vocab_yaml_exists:
        try:
            with open(vocab_yaml_path, "r", encoding="utf-8") as _vf:
                vocab_yaml_content = _vf.read()
        except Exception as _e:
            logger.warning("settings: vocab YAML read failed: %s", _e)
            vocab_yaml_content = ""

    return request.app.state.templates.TemplateResponse(
        request, "auth/settings.html", {"current_user": current, "api_key_masked": masked,
         "api_key_set": bool(api_key),
         "strada_version": strada_version,
         "python_version": platform.python_version(),
         "module_stats": module_stats,
         "about_info": about_info,
         "system_info": system_info,
         "path_settings": path_settings,
         "ei_sys_cfg": ei_sys_cfg,
         "all_projects": all_projects,
         "active_tab": active_tab,
         "embedding_catalogue": embedding_catalogue,
         "embedding_active_id": embedding_active_id,
         "llm_backend":           llm_backend if llm_backend in BACKENDS else "",
         "llm_problem":           llm_problem,
         "anthropic_model":       anthropic_model,
         "ollama_url":            ollama_url,
         "ollama_model":          ollama_model,
         "ollama_timeout_factor": ollama_timeout_factor,
         "vocab_yaml_content":    vocab_yaml_content,
         "vocab_yaml_path":       vocab_yaml_path,
         "smtp_settings":         smtp_settings,
         "vocab_yaml_exists":     vocab_yaml_exists,
         })


@router.post("/admin/settings/api-key")
def update_api_key(
    request: Request,
    api_key: str = Form(...),
    db: Session = Depends(get_db),
):
    current = get_current_user(request, db)
    if not current or current.role != "admin":
        return RedirectResponse(url="/", status_code=303)

    set_setting(db, "anthropic_api_key", api_key.strip(), current.id)
    log_action(db, current, "updated", "Updated Anthropic API key",
               entity_type="settings", entity_id="anthropic_api_key")
    db.commit()
    return RedirectResponse(url="/admin/settings", status_code=303)


@router.post("/admin/settings/llm-backend")
def update_llm_backend(
    request: Request,
    llm_backend:           str   = Form(""),
    anthropic_model:       str   = Form(""),
    ollama_url:            str   = Form("http://localhost:11434"),
    ollama_model:          str   = Form("mistral"),
    ollama_timeout_factor: str   = Form("3"),
    db: Session = Depends(get_db),
):
    """Persist LLM backend selection to AppSetting (v0.46)."""
    current = get_current_user(request, db)
    if not current or current.role != "admin":
        return RedirectResponse(url="/", status_code=303)

    from core.pipeline._anthropic import BACKENDS
    backend = llm_backend.strip().lower()
    if backend not in BACKENDS:                       # never replaced by another engine: nothing is saved
        return RedirectResponse(url="/admin/settings?tab=admin&llm_msg=invalid", status_code=303)

    try:
        factor = max(1.0, min(10.0, float(ollama_timeout_factor)))
    except ValueError:
        factor = 3.0

    # Projects that already hold data stay pinned to the LLM they were processed with.
    from packages.settings.services import model_pin_service as _pins
    _pins.pin_processed_projects(db)
    db.commit()

    set_setting(db, "llm.backend",              backend,                       current.id)
    cloud_model = anthropic_model.strip()
    if re.fullmatch(r"claude-[A-Za-z0-9.-]{1,53}", cloud_model):       # anything else keeps the model in place
        set_setting(db, "llm.anthropic_model",  cloud_model,                   current.id)
    set_setting(db, "llm.ollama_url",           ollama_url.strip()   or "http://localhost:11434", current.id)
    set_setting(db, "llm.ollama_model",         ollama_model.strip() or "mistral",                current.id)
    set_setting(db, "llm.ollama_timeout_factor", str(factor),                  current.id)
    blocked = sum(1 for r in _pins.describe_all(db) if r["locked"] and not r["llm_matches"])
    log_action(db, current, "updated",
               f"LLM backend set to {backend}"
               + (f" — {blocked} pinned project(s) now blocked until the LLM is restored or unlocked" if blocked else ""),
               entity_type="settings", entity_id="llm.backend")
    db.commit()
    return RedirectResponse(url="/admin/settings?tab=admin", status_code=303)


# ──────────────────────────────────────────────
# Theme toggle API
# ──────────────────────────────────────────────

# ──────────────────────────────────────────────
# Save path settings
# ──────────────────────────────────────────────

@router.post("/settings/notifications/digest")
async def save_digest_preferences(request: Request, db: Session = Depends(get_db)):
    """Save per-user email digest preferences (Option D P1)."""
    from core.auth import get_current_user
    user = get_current_user(request, db)
    if not user:
        from fastapi.responses import RedirectResponse
        return RedirectResponse(url="/login", status_code=302)
    form = await request.form()
    enabled  = "email_digest_enabled" in form
    freq     = form.get("email_digest_frequency", "daily")
    user.email_digest_enabled   = enabled
    user.email_digest_frequency = freq if freq in ("daily", "weekly") else "daily"
    db.commit()
    from fastapi.responses import RedirectResponse
    return RedirectResponse(url="/admin/settings?tab=notifications&saved=1", status_code=303)


@router.post("/settings/notifications/smtp")
async def save_smtp_settings(request: Request, db: Session = Depends(get_db)):
    """Save global SMTP config in app_settings (admin only, Option D P1)."""
    from core.auth import get_current_user
    user = get_current_user(request, db)
    if not user or user.role != "admin":
        from fastapi.responses import JSONResponse
        return JSONResponse({"ok": False, "error": "Admin only"}, status_code=403)
    form = await request.form()
    from core.models import set_setting
    for key in ("smtp_host", "smtp_port", "smtp_user", "smtp_from",
                "digest_send_hour"):
        val = form.get(key, "")
        if val:
            set_setting(db, key, val, user_id=user.id)
    # Password only if provided (avoid overwriting with empty)
    pw = form.get("smtp_password", "")
    if pw:
        set_setting(db, "smtp_password", pw, user_id=user.id)
    tls = "true" if "smtp_tls" in form else "false"
    set_setting(db, "smtp_tls", tls, user_id=user.id)
    set_setting(db, "re_external_emails", "true" if "re_external_emails" in form else "false", user_id=user.id)
    db.commit()
    from fastapi.responses import RedirectResponse
    return RedirectResponse(url="/admin/settings?tab=notifications&saved=1", status_code=303)


@router.post("/admin/settings/vocab")
async def save_vocab_keywords(request: Request, db: Session = Depends(get_db)):
    """VOCAB-01 — Save anchor keyword YAML from admin settings editor."""
    current = get_current_user(request, db)
    if not current or current.role != "admin":
        from fastapi.responses import JSONResponse as _JR
        return _JR({"error": "Forbidden"}, status_code=403)

    form = await request.form()
    content = form.get("vocab_yaml", "").strip()

    if not content:
        return RedirectResponse(
            url="/admin/settings?tab=vocab&msg=empty", status_code=303
        )

    try:
        from core.pipeline.vocab_loader import save_yaml
        save_yaml(content)
        log_action(db, current, "vocab_keywords_updated",
                   f"Updated anchor_keywords.yaml ({len(content)} bytes)")
    except Exception as exc:
        return RedirectResponse(
            url=f"/admin/settings?tab=vocab&msg=error&detail={internal_error_ref(exc)}",
            status_code=303,
        )

    return RedirectResponse(url="/admin/settings?tab=vocab&msg=saved", status_code=303)


@router.post("/admin/settings/vocab/extract")
async def extract_vocab_from_corpus(request: Request, db: Session = Depends(get_db)):
    """VOCAB-02 — Extract candidate vocabulary terms from a project corpus using LLM."""
    current = get_current_user(request, db)
    if not current or current.role != "admin":
        from fastapi.responses import JSONResponse as _JR
        return _JR({"error": "Forbidden"}, status_code=403)

    form = await request.form()
    project_id_str = form.get("project_id", "").strip()
    from core.api_helpers import body_int
    max_passages   = body_int(form.get("max_passages"), 40)

    if not project_id_str or not project_id_str.isdigit():
        from fastapi.responses import JSONResponse as _JR
        return _JR({"ok": False, "error": "project_id required"}, status_code=400)

    project_id = int(project_id_str)

    api_key = get_api_key(db)

    try:
        from core.pipeline.vocab_extractor import extract_vocab_candidates, generate_yaml_patch
        result = (await run_in_threadpool(lambda: extract_vocab_candidates(
            db,
            project_id  = project_id,
            api_key     = api_key,
            max_passages= min(max(5, max_passages), 100),
        )))
        patch_yaml = generate_yaml_patch(result.new_terms)
        log_action(db, current, "vocab_extraction_run",
                   f"VOCAB-02 extraction: project={project_id} "
                   f"passages={result.passages_scanned} new_terms={result.total_new}")
        db.commit()
        from fastapi.responses import JSONResponse as _JR
        return _JR({"ok": True, "result": result.to_dict(), "patch_yaml": patch_yaml})
    except Exception as exc:
        logger.error("vocab extract error: %s", exc)
        from fastapi.responses import JSONResponse as _JR
        return _JR({"ok": False, "error": internal_error_ref(exc)}, status_code=500)


@router.post("/admin/settings/embedding-model")
def update_embedding_model(
    request: Request,
    model_id: str = Form(...),
    db: Session = Depends(get_db),
):
    """Save the selected RAG embedding model and trigger background warm-up."""
    current = get_current_user(request, db)
    if not current or current.role != "admin":
        # (No local `import RedirectResponse` here: it made the name function-local and
        # raised UnboundLocalError on every non-admin-branch return below.)
        return RedirectResponse("/login", status_code=303)

    from packages.settings.services.embedding_service import (
        EMBEDDING_MODELS, get_active_model_id, set_active_model_id,
    )
    # Outcome is reported through ?emb_msg= (rendered by auth/settings.html); the app has
    # no flash() helper — calling one here used to raise NameError after the model was saved.
    valid_ids = {m["id"] for m in EMBEDDING_MODELS}
    if model_id not in valid_ids:
        return RedirectResponse("/admin/settings?tab=admin&emb_msg=invalid#rag-reindex", status_code=303)

    previous_id = get_active_model_id(db)
    try:
        # Projects that already hold data keep the model they were built with: pin them
        # before the default moves (the default only applies to new projects).
        from packages.settings.services.model_pin_service import pin_processed_projects
        pin_processed_projects(db)
        set_active_model_id(
            db,
            model_id=model_id,
            updated_by=current.id,
            warm_up=True,
        )
        if previous_id != model_id:
            log_action(db, current, "updated",
                       f"Changed RAG embedding model: {previous_id} -> {model_id}",
                       entity_type="settings", entity_id="rag.embedding_model")
            db.commit()
    except Exception as exc:
        logger.error("Failed to update embedding model: %s", exc)
        return RedirectResponse("/admin/settings?tab=admin&emb_msg=failed#rag-reindex", status_code=303)

    outcome = "changed" if previous_id != model_id else "unchanged"
    return RedirectResponse(f"/admin/settings?tab=admin&emb_msg={outcome}#rag-reindex", status_code=303)


@router.post("/admin/settings/paths")
async def save_paths(request: Request, db: Session = Depends(get_db)):
    """Save configurable directory paths and migrate existing project files."""
    import os, shutil, tempfile

    current = get_current_user(request, db)
    if not current or current.role != "admin":
        return RedirectResponse(url="/", status_code=303)

    form = await request.form()

    # ── Capture old document root before saving ──────────────────────────────
    # No setting: files live under the STRADA folder (uploads/) or, before v0.67, in the temporary folder
    _strada_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    _default_roots = [os.path.join(_strada_root, "uploads"), os.path.join(tempfile.gettempdir(), "strada_docstore")]
    old_doc_root = get_setting(db, "paths.document_upload_dir", "").strip()
    old_roots = [old_doc_root] if old_doc_root else _default_roots

    # ── Save all path settings ───────────────────────────────────────────────
    path_keys = [
        "paths.document_upload_dir",
        "paths.project_export_dir",
        "paths.log_dir",
        "paths.log_archive_dir",
    ]
    for key in path_keys:
        value = form.get(key, "").strip()
        if value:
            set_setting(db, key, value)
    db.commit()

    # ── Migrate document files if upload root changed ────────────────────────
    new_doc_root = get_setting(db, "paths.document_upload_dir", "").strip() or _default_roots[0]

    moved_total = 0
    errors_total = []

    if any(os.path.normpath(r) != os.path.normpath(new_doc_root) for r in old_roots):
        projects = db.query(Project).filter(Project.archived == False).all()
        for project in projects:
            slug = slugify_project(project.name)

            # Old layout used project_id as subfolder
            new_dir = os.path.join(new_doc_root, slug)
            old_dirs = [os.path.join(r, sub) for r in old_roots for sub in (str(project.id), slug)]

            for old_dir in old_dirs:
                if not os.path.isdir(old_dir):
                    continue
                if os.path.normpath(old_dir) == os.path.normpath(new_dir):
                    continue
                os.makedirs(new_dir, exist_ok=True)
                for fname in os.listdir(old_dir):
                    src = os.path.join(old_dir, fname)
                    dst = os.path.join(new_dir, fname)
                    if os.path.isfile(src):
                        try:
                            if not os.path.exists(dst):
                                shutil.move(src, dst)
                            else:
                                shutil.copy2(src, dst)
                                os.remove(src)
                            moved_total += 1
                        except Exception as exc:
                            errors_total.append(f"{project.name}/{fname}: {internal_error_ref(exc)}")

    summary = f"Paths saved. {moved_total} file(s) migrated to new root."
    if errors_total:
        summary += f" {len(errors_total)} error(s): " + "; ".join(errors_total[:3])

    log_action(db, current, "updated",
               f"Updated directory path settings — {summary}",
               entity_type="settings", entity_id="paths")
    db.commit()
    return RedirectResponse(url="/admin/settings?tab=admin&msg=paths_saved", status_code=303)


# ──────────────────────────────────────────────
# Configuration backup download
# ──────────────────────────────────────────────

@router.get("/api/v1/admin/embedding-status")
def embedding_status(request: Request, db: Session = Depends(get_db)):
    """Return current warm-up status for all embedding models (JSON, admin only)."""
    from starlette.responses import JSONResponse
    current = get_current_user(request, db)
    if not current or current.role != "admin":
        return JSONResponse({"error": "forbidden"}, status_code=403)
    from packages.settings.services.embedding_service import get_all_model_statuses
    return JSONResponse(get_all_model_statuses())


@router.get("/admin/settings/backup")
def download_config_backup(request: Request, db: Session = Depends(get_db)):
    """Export app settings + users + project members as a JSON backup."""
    import json as _json
    # (AppSettings, User, ProjectMember, Project imported at module level)

    current = get_current_user(request, db)
    if not current or current.role != "admin":
        return RedirectResponse(url="/", status_code=303)

    # Settings (redact sensitive keys)
    settings_rows = db.query(AppSettings).all()
    settings_export = {}
    for s in settings_rows:
        val = s.value
        if "api_key" in s.key.lower() or "password" in s.key.lower():
            val = "*** REDACTED ***"
        settings_export[s.key] = val

    # Users (no password hashes)
    users_export = [
        {
            "id": u.id, "username": u.username,
            "display_name": u.display_name,
            "role": u.role, "active": u.active,
            "created_at": u.created_at.isoformat() if u.created_at else None,
            # v0.38 — contact fields
            "email":        u.email,
            "phone_office": u.phone_office,
            "phone_mobile": u.phone_mobile,
        }
        for u in db.query(User).all()
    ]

    # Project members
    members_export = [
        {
            "project_id": m.project_id,
            "project_name": m.project.name if m.project else None,
            "user_id": m.user_id,
            "username": m.user.username if m.user else None,
            "role": m.role,
            "granted_at": m.granted_at.isoformat() if m.granted_at else None,
            "granted_by_username": m.grantor.username if m.grantor else None,
        }
        for m in db.query(ProjectMember).all()
    ]

    from packages.core import __version__ as v
    backup = {
        "export_type": "strada_config_backup",
        "version": v,
        "exported_at": utcnow().isoformat() + "Z",
        "exported_by": current.username,
        "settings": settings_export,
        "users": users_export,
        "project_members": members_export,
    }

    ts = utcnow().strftime("%Y%m%d_%H%M%S")
    filename = f"strada_config_backup_{ts}.json"

    log_action(db, current, "exported", f"Downloaded configuration backup {filename}",
               entity_type="settings", entity_id="backup")
    db.commit()

    from fastapi.responses import Response
    return Response(
        content=_json.dumps(backup, indent=2, default=str),
        media_type="application/json",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


# ──────────────────────────────────────────────
# Project Members management
# ──────────────────────────────────────────────

@router.get("/admin/project-members", response_class=HTMLResponse)
def project_members_page(request: Request, db: Session = Depends(get_db)):
    """Admin page: manage user roles per project — cross-project view."""
    current = get_current_user(request, db)
    if not current or current.role != "admin":
        return RedirectResponse(url="/", status_code=303)

    # (Project, User, ProjectMember, PROJECT_MEMBER_ROLES imported at module level)
    projects = db.query(Project).filter(Project.archived == False).order_by(Project.name).all()
    users = db.query(User).filter(User.active == True).order_by(User.username).all()
    members = db.query(ProjectMember).all()

    # Build lookup: project_id → {user_id: role}
    membership_map = {}
    for m in members:
        membership_map.setdefault(m.project_id, {})[m.user_id] = m.role

    # Cross-project view: user_id → {project_id: role}
    user_projects_map = {}
    for m in members:
        user_projects_map.setdefault(m.user_id, {})[m.project_id] = m.role

    proj_name_map = {p.id: p.name for p in projects}

    return request.app.state.templates.TemplateResponse(
        request, "auth/project_members.html", {
            "current_user":     current,
        "user":             current,
            "projects":         projects,
            "users":            users,
            "membership_map":   membership_map,
            "user_projects_map": user_projects_map,
            "proj_name_map":    proj_name_map,
            "roles":            PROJECT_MEMBER_ROLES,
        })


@router.get("/admin/settings/import", response_class=HTMLResponse)
def import_config_page(request: Request, db: Session = Depends(get_db)):
    """Selective settings import page."""
    user = get_current_user(request, db)
    if not user or user.role != "admin":
        return RedirectResponse(url="/", status_code=303)
    ctx = get_sidebar_context(db, None)
    ctx.update({"request": request, "current_user": user})
    return request.app.state.templates.TemplateResponse(
        request, "auth/import_settings.html", ctx)


@router.post("/admin/settings/import")
async def import_config_apply(
    request: Request,
    db: Session = Depends(get_db),
    backup_file: UploadFile = File(...),
):
    """Apply selective settings import from a JSON backup."""
    user = get_current_user(request, db)
    if not user or user.role != "admin":
        return JSONResponse({"error": "Forbidden"}, status_code=403)

    try:
        raw = await read_upload(backup_file, BACKUP_LIMIT)
        data = json.loads(raw)
    except Exception as e:
        return JSONResponse({"error": f"Invalid JSON: {internal_error_ref(e)}"}, status_code=400)

    if data.get("export_type") != "strada_config_backup":
        return JSONResponse({"error": "Not a valid STRADA config backup"}, status_code=400)

    # Parse selected keys from form
    form = await request.form()
    selected_keys = [k.replace("sel_", "") for k in form.keys() if k.startswith("sel_")]

    settings_section = data.get("settings", {})
    imported = []
    skipped = []

    for key in selected_keys:
        if key not in settings_section:
            skipped.append(key)
            continue
        val = settings_section[key]
        if val == "*** REDACTED ***":
            skipped.append(key)
            continue
        # Upsert the setting
        existing = db.query(AppSettings).filter(AppSettings.key == key).first()
        if existing:
            existing.value = str(val)
        else:
            db.add(AppSettings(key=key, value=str(val)))
        imported.append(key)

    db.commit()
    log_action(db, user, "imported", f"Selective config import: {len(imported)} settings",
               entity_type="settings")

    return JSONResponse({
        "imported": imported,
        "skipped": skipped,
        "total": len(imported),
    })


@router.post("/admin/settings/restore")
async def restore_config(
    request: Request,
    db: Session = Depends(get_db),
):
    """
    Extended selective restore: settings + users + project_members.
    Accepts JSON body sent by the new import_settings.html UI.
    Modes:
      overwrite — existing records updated; missing records created
      append    — only missing records created; existing never touched
    """
    user = get_current_user(request, db)
    if not user or user.role != "admin":
        return JSONResponse({"error": "Forbidden"}, status_code=403)

    try:
        payload = await request.json()
    except Exception:
        return JSONResponse({"error": "Invalid JSON body"}, status_code=400)

    mode         = payload.get("mode", "overwrite")   # overwrite | append
    backup       = payload.get("backup", {})
    sel_settings = payload.get("settings", [])        # list of setting keys
    sel_user_ids = payload.get("users", [])           # list of user IDs from backup
    sel_mem_idxs = payload.get("member_indices", [])  # list of indices into backup.project_members

    if backup.get("export_type") != "strada_config_backup":
        return JSONResponse({"error": "Not a valid STRADA config backup"}, status_code=400)

    result = {
        "settings_imported": 0, "settings_skipped": 0,
        "users_created": 0, "users_updated": 0, "users_skipped": 0,
        "members_created": 0, "members_skipped": 0,
    }

    # ── Settings ──────────────────────────────────────────────────────────────
    settings_data = backup.get("settings", {})
    for key in sel_settings:
        val = settings_data.get(key)
        if val is None or val == "*** REDACTED ***":
            result["settings_skipped"] += 1
            continue
        existing = db.query(AppSettings).filter(AppSettings.key == key).first()
        if existing:
            if mode == "append":
                result["settings_skipped"] += 1
                continue
            existing.value = str(val)
            existing.updated_by = user.id
        else:
            db.add(AppSettings(key=key, value=str(val), updated_by=user.id))
        result["settings_imported"] += 1

    # ── Users ──────────────────────────────────────────────────────────────────
    backup_users = {u["id"]: u for u in backup.get("users", [])}
    for uid in sel_user_ids:
        bu = backup_users.get(uid)
        if not bu:
            continue
        existing = db.query(User).filter(User.username == bu["username"]).first()
        if existing:
            if mode == "append":
                result["users_skipped"] += 1
                continue
            existing.display_name = bu.get("display_name", existing.display_name)
            existing.role         = bu.get("role", existing.role)
            existing.active       = bu.get("active", existing.active)
            if "email"        in bu: existing.email        = bu["email"]
            if "phone_office" in bu: existing.phone_office = bu["phone_office"]
            if "phone_mobile" in bu: existing.phone_mobile = bu["phone_mobile"]
            result["users_updated"] += 1
        else:
            new_user = User(
                username     = bu["username"],
                display_name = bu.get("display_name", bu["username"]),
                password_hash= hash_password("ChangeMe123!"),
                role         = bu.get("role", "analyst"),
                active       = bu.get("active", True),
                email        = bu.get("email"),
                phone_office = bu.get("phone_office"),
                phone_mobile = bu.get("phone_mobile"),
            )
            db.add(new_user)
            result["users_created"] += 1

    # ── Project members ───────────────────────────────────────────────────────
    backup_members = backup.get("project_members", [])
    for idx in sel_mem_idxs:
        if idx >= len(backup_members):
            continue
        bm = backup_members[idx]
        target_user    = db.query(User).filter(User.username == bm.get("username")).first()
        target_project = db.query(Project).filter(Project.name == bm.get("project_name")).first()
        if not target_user or not target_project:
            result["members_skipped"] += 1
            continue
        existing_member = db.query(ProjectMember).filter(
            ProjectMember.project_id == target_project.id,
            ProjectMember.user_id    == target_user.id,
        ).first()
        if existing_member:
            if mode == "append":
                result["members_skipped"] += 1
                continue
            existing_member.role = bm.get("role", existing_member.role)
        else:
            db.add(ProjectMember(
                project_id = target_project.id,
                user_id    = target_user.id,
                role       = bm.get("role", "analyst"),
                granted_by = user.id,
            ))
        result["members_created"] += 1

    db.commit()
    log_action(db, user, "restored",
               f"Config restore ({mode}): {result['settings_imported']} settings, "
               f"{result['users_created'] + result['users_updated']} users, "
               f"{result['members_created']} memberships",
               entity_type="settings")
    db.commit()
    return JSONResponse(result)


@router.post("/admin/project-members/set")
async def set_project_member(request: Request, db: Session = Depends(get_db)):
    """Set or remove a user's role on a project.
    Allowed by: admin STRADA (any project) OR project admin (own project).
    """
    current = get_current_user(request, db)
    if not current:
        return RedirectResponse(url="/", status_code=303)

    from core.models import ProjectMember, PROJECT_MEMBER_ROLES
    form = await request.form()
    project_id = int(form.get("project_id", 0))
    user_id    = int(form.get("user_id", 0))
    role       = form.get("role", "").strip()
    # Optional: caller can pass ?next= to control redirect destination
    next_url   = form.get("next", "").strip()

    # Permission: admin STRADA OR admin on this specific project
    is_strada_admin  = current.role == "admin"
    is_project_admin = db.query(ProjectMember).filter(
        ProjectMember.project_id == project_id,
        ProjectMember.user_id    == current.id,
        ProjectMember.role       == "admin",
    ).first() is not None

    if not is_strada_admin and not is_project_admin:
        return RedirectResponse(url="/", status_code=303)

    existing = db.query(ProjectMember).filter(
        ProjectMember.project_id == project_id,
        ProjectMember.user_id    == user_id,
    ).first()

    if role == "remove" or not role:
        if existing:
            db.delete(existing)
            log_action(db, current, "deleted",
                       f"Removed user #{user_id} from project #{project_id}",
                       entity_type="project_member", project_id=project_id)
    elif role in PROJECT_MEMBER_ROLES:
        if existing:
            existing.role = role
        else:
            db.add(ProjectMember(
                project_id=project_id,
                user_id=user_id,
                role=role,
                granted_by=current.id,
            ))
        log_action(db, current, "updated",
                   f"Set user #{user_id} role='{role}' on project #{project_id}",
                   entity_type="project_member", project_id=project_id)

    db.commit()

    # Redirect back to project settings if caller came from there,
    # otherwise fall back to the global admin view.
    if next_url:
        return RedirectResponse(url=next_url, status_code=303)
    if is_project_admin and not is_strada_admin:
        return RedirectResponse(
            url=f"/projects/{project_id}/settings?tab=members&msg=saved",
            status_code=303,
        )
    return RedirectResponse(url="/admin/project-members", status_code=303)


@router.post("/api/theme")
async def toggle_theme(request: Request, db: Session = Depends(get_db)):
    current = get_current_user(request, db)
    if not current:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    body = await request.json()
    theme = body.get("theme", "dark")
    if theme not in ("dark","light","high-contrast","blue","green"):
        theme = "dark"

    current.theme = theme
    db.commit()
    return JSONResponse({"status": "ok", "theme": theme})


# ── Global Workspace (v0.36 — collaboration) ──────────────────────────────────

@router.get("/workspace", response_class=HTMLResponse)
def global_workspace(request: Request, db: Session = Depends(get_db)):
    """
    Global personal dashboard — aggregates all the user's projects:
    - Assigned DCs (all projects)
    - Notifications non lues (tous projets)
    - Pour les admins : couverture d'assignation par projet
    """
    from fastapi.responses import RedirectResponse as _RR
    user = get_current_user(request, db)
    if not user:
        return _RR("/login", status_code=302)

    from core.models import (
        ProjectMember, Project, DOMActivation, ProjectNotification
    )
    from packages.dc_dashboard.services.state_service import get_dc_state, DO_CYCLE_ORDER
    from core.auth import get_unread_notification_count

    # Accessible projects
    memberships = (
        db.query(ProjectMember)
        .filter(ProjectMember.user_id == user.id)
        .all()
    ) if user.role != "admin" else []

    if user.role == "admin":
        projects = db.query(Project).filter(Project.archived == False).all()
        my_project_ids = {p.id for p in projects}
        role_map = {p.id: "admin" for p in projects}
    else:
        my_project_ids = {m.project_id for m in memberships}
        role_map = {m.project_id: m.role for m in memberships}
        projects = db.query(Project).filter(
            Project.id.in_(my_project_ids),
            Project.archived == False,
        ).all()

    # DCs assigned to me — all projects
    my_dcs = []
    if my_project_ids:
        activations = (
            db.query(DOMActivation)
            .filter(
                DOMActivation.project_id.in_(my_project_ids),
                DOMActivation.assigned_to == user.id,
                DOMActivation.active == True,
            )
            .all()
        )
        proj_map = {p.id: p for p in projects}
        for act in activations:
            state = get_dc_state(db, project_id=act.project_id, dc_anchor_id=act.dom_node_id)
            my_dcs.append({
                "dc_anchor_id":   act.dom_node_id,
                "dc_label":       state["dc_label"],
                "do_cycle_state": state["do_cycle"]["state"],
                "do_cycle_pct":   state["do_cycle"]["progress_pct"],
                "budget_state":   state["budget"]["state"],
                "roadmap_state":  state["roadmap"]["state"],
                "project_id":     act.project_id,
                "project_name":   proj_map.get(act.project_id, type("P", (), {"name": "?"})()).name,
                "assigned_at":    act.assigned_at,
            })
        my_dcs.sort(key=lambda x: (DO_CYCLE_ORDER.get(x["do_cycle_state"], 0), x["project_name"]))

    # Unread notifications — all projects
    notifications = (
        db.query(ProjectNotification)
        .filter(
            ProjectNotification.recipient_id == user.id,
            ProjectNotification.read_at == None,
            ProjectNotification.project_id.in_(my_project_ids),
        )
        .order_by(ProjectNotification.created_at.desc())
        .limit(30)
        .all()
    ) if my_project_ids else []

    # Admin stats per project
    admin_stats = []
    if user.role == "admin" or any(r == "admin" for r in role_map.values()):
        for project in projects:
            if role_map.get(project.id) != "admin":
                continue
            total = db.query(DOMActivation).filter(
                DOMActivation.project_id == project.id,
                DOMActivation.active == True,
            ).count()
            assigned = db.query(DOMActivation).filter(
                DOMActivation.project_id == project.id,
                DOMActivation.active == True,
                DOMActivation.assigned_to != None,
            ).count()
            admin_stats.append({
                "project":       project,
                "total_dc":      total,
                "assigned_dc":   assigned,
                "coverage_pct":  round(assigned / total * 100) if total else 0,
            })

    unread_count = get_unread_notification_count(db, user.id)

    from packages.core import __version__ as _v
    ctx = {
        "request":       request,
        "current_user":  user,
        "my_dcs":        my_dcs,
        "notifications": notifications,
        "admin_stats":   admin_stats,
        "projects":      projects,
        "role_map":      role_map,
        "unread_count":  unread_count,
        "strada_version": _v,
        "csrf_token":    getattr(request.state, "csrf_token", ""),
    }
    return request.app.state.templates.TemplateResponse(
        request, "collaboration/workspace.html", ctx)


@router.post("/notifications/{notification_id}/open", response_class=JSONResponse)
def open_notification(request: Request, notification_id: int, db: Session = Depends(get_db)):
    """Mark one of the user's notifications as read, and say which page it speaks of."""
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Unauthorized"}, status_code=401)
    from core.models import ProjectNotification
    from packages.notifications.services.link_service import url_of
    n = db.query(ProjectNotification).filter_by(id=notification_id, recipient_id=user.id).first()
    if n is None:
        return JSONResponse({"error": "Not found"}, status_code=404)
    url = url_of(db, n)
    n.read_at = n.read_at or utcnow()
    db.commit()
    return JSONResponse({"url": url})


@router.post("/workspace/mark-read", response_class=JSONResponse)
def workspace_mark_read(request: Request, db: Session = Depends(get_db)):
    """Mark all unread notifications as read (global)."""
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Unauthorized"}, status_code=401)
    from core.models import ProjectNotification
    db.query(ProjectNotification).filter(
        ProjectNotification.recipient_id == user.id,
        ProjectNotification.read_at == None,
    ).update({"read_at": utcnow()})
    db.commit()
    return JSONResponse({"ok": True})


# ──────────────────────────────────────────────────────────────────────────────
# Project Backup & Restore
# ──────────────────────────────────────────────────────────────────────────────

@router.get("/projects/{project_id}/backup")
def project_backup_download(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
):
    """Download a full project backup ZIP (data + files + vocab)."""
    from fastapi.responses import Response
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    from core.auth import get_project_role
    role = get_project_role(db, user, project_id)
    if role not in ("admin", "analyst") and user.role != "admin":
        return JSONResponse({"error": "Forbidden"}, status_code=403)

    try:
        from packages.core.services.backup_service import export_project
        zip_bytes, filename = export_project(db, project_id)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=404)
    except Exception as e:
        logger.error("backup_download: project=%d error=%s", project_id, e)
        return JSONResponse({"error": "Backup generation failed"}, status_code=500)

    log_action(db, user, "exported",
               f"Downloaded project backup '{filename}'",
               entity_type="project", entity_id=str(project_id),
               project_id=project_id)
    db.commit()

    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/admin/restore", response_class=HTMLResponse)
def project_restore_page(request: Request, db: Session = Depends(get_db)):
    """Admin page — restore a project from a backup ZIP."""
    user = get_current_user(request, db)
    if not user or user.role != "admin":
        return RedirectResponse(url="/", status_code=303)
    from core.auth import get_sidebar_context
    ctx = get_sidebar_context(db, None)
    ctx.update({
        "request": request,
        "current_user": user,
        "csrf_token": getattr(request.state, "csrf_token", ""),
    })
    return request.app.state.templates.TemplateResponse(
        request, "auth/restore.html", ctx)


@router.post("/admin/restore/upload")
async def project_restore_upload(
    request: Request,
    backup_file: UploadFile = File(...),
    mode: str = Form("new"),
    db: Session = Depends(get_db),
):
    """Apply a project backup ZIP to this STRADA instance."""
    user = get_current_user(request, db)
    if not user or user.role != "admin":
        return JSONResponse({"error": "Forbidden"}, status_code=403)

    if not backup_file.filename.endswith(".zip"):
        return JSONResponse({"error": "File must be a .zip backup"}, status_code=400)

    # FIX: validate ZIP magic bytes (PK) before processing
    # FIX: enforce max upload size (200 MB) at route level
    _MAX_RESTORE_SIZE = 200 * 1024 * 1024
    try:
        zip_bytes = await read_upload(backup_file, BACKUP_LIMIT)
    except Exception:
        return JSONResponse({"error": "Failed to read uploaded file"}, status_code=400)

    if len(zip_bytes) > _MAX_RESTORE_SIZE:
        return JSONResponse(
            {"error": f"File too large ({len(zip_bytes) // (1024*1024)} MB — max 200 MB)"},
            status_code=413,
        )
    if not zip_bytes.startswith(b"PK"):
        return JSONResponse({"error": "Uploaded file is not a valid ZIP archive"}, status_code=400)

    try:
        from packages.core.services.backup_service import restore_project
        result = restore_project(db, zip_bytes, mode=mode, owner_id=user.id)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    except Exception as e:
        logger.error("project_restore: error=%s", e, exc_info=True)
        return JSONResponse({"error": f"Restore failed: {internal_error_ref(e)}"}, status_code=500)

    log_action(db, user, "imported",
               f"Restored project '{result['project_name']}' from backup "
               f"({len(result['tables_restored'])} tables, {result['files_restored']} files)",
               entity_type="project", entity_id="restore")
    db.commit()

    return JSONResponse(result)


# ── Database Maintenance ───────────────────────────────────────────────────────

@router.get("/admin/settings/maintenance", response_class=JSONResponse)
def maintenance_health(request: Request, db: Session = Depends(get_db)):
    """Return DB health snapshot for the maintenance panel (HTMX polling)."""
    current = get_current_user(request, db)
    if not current or current.role != "admin":
        return JSONResponse({"error": "Forbidden"}, status_code=403)

    from packages.maintenance.services.db_maintenance_service import get_db_health
    try:
        health = get_db_health(db)
    except Exception as exc:
        logger.exception("maintenance_health failed")
        return JSONResponse({"error": internal_error_ref(exc)}, status_code=500)

    return JSONResponse(health)


@router.post("/admin/settings/maintenance/run")
async def maintenance_run(
    request: Request,
    db: Session = Depends(get_db),
):
    """
    Execute a maintenance operation.
    Form fields:
        operation : analyze | vacuum | vacuum_full | reindex | cluster | purge | purge_dry
    """
    current = get_current_user(request, db)
    if not current or current.role != "admin":
        return JSONResponse({"error": "Forbidden"}, status_code=403)

    form = await request.form()
    operation = (form.get("operation") or "").strip()

    from packages.maintenance.services.db_maintenance_service import (
        run_analyze, run_vacuum_analyze, run_reindex, run_cluster, run_purge,
    )

    ALLOWED = {"analyze", "vacuum", "vacuum_full", "reindex", "cluster",
               "purge", "purge_dry"}
    if operation not in ALLOWED:
        return JSONResponse({"error": f"Unknown operation: {operation}"}, status_code=400)

    try:
        if operation == "analyze":
            result = (await run_in_threadpool(lambda: run_analyze(db)))
        elif operation == "vacuum":
            result = run_vacuum_analyze(db, full=False)
        elif operation == "vacuum_full":
            result = run_vacuum_analyze(db, full=True)
        elif operation == "reindex":
            result = (await run_in_threadpool(lambda: run_reindex(db)))
        elif operation == "cluster":
            result = (await run_in_threadpool(lambda: run_cluster(db)))
        elif operation == "purge":
            result = (await run_in_threadpool(lambda: run_purge(db, dry_run=False)))
        elif operation == "purge_dry":
            result = (await run_in_threadpool(lambda: run_purge(db, dry_run=True)))
        else:
            result = {"ok": False, "error": "Unknown operation"}
    except Exception as exc:
        logger.exception("maintenance_run failed: operation=%s", operation)
        return JSONResponse({"ok": False, "error": internal_error_ref(exc)}, status_code=500)

    log_action(db, current, "executed",
               f"DB maintenance: {operation} — "
               f"{result.get('tables_processed', result.get('indexes_processed', '?'))} objects "
               f"in {result.get('duration_ms', 0)} ms",
               entity_type="maintenance", entity_id=operation)
    db.commit()

    return JSONResponse(result)


# ── AUTH-01: JWT + API Key endpoints ──────────────────────────────────────────

@router.post("/api/v1/auth/token")
async def create_token(request: Request, db: Session = Depends(get_db)):
    """
    Exchange username+password for a JWT access token.
    Returns: {access_token, token_type, expires_in}
    """
    form = await request.form()
    username = (form.get("username") or "").strip()
    password = (form.get("password") or "")

    if not username or not password:
        return JSONResponse(
            {"error": {"code": "missing_credentials", "message": "username and password required"}},
            status_code=400,
        )

    ip, acct = _get_client_ip(request), _account_key(username)
    if _is_rate_limited(db, ip) or _is_rate_limited(db, acct):
        return JSONResponse(
            {"error": {"code": "locked", "message": "Too many failed attempts — try again later"}},
            status_code=429,
        )

    from packages.core.auth.passwords import verify_password
    user = db.query(User).filter(User.username == username, User.active == True).first()
    if user is None:
        _equalise_timing(password)
    if not user or not verify_password(password, user.password_hash):
        _record_failed_attempt(db, ip)
        _record_failed_attempt(db, acct)
        return JSONResponse(
            {"error": {"code": "invalid_credentials", "message": "Invalid username or password"}},
            status_code=401,
        )
    _clear_attempts(db, ip)
    _clear_attempts(db, acct)

    from packages.core.auth.jwt_service import generate_jwt, _jwt_ttl_seconds
    token = generate_jwt(user.id, user.username, user.role)
    log_action(db, user, "login", "JWT token issued", entity_type="auth", entity_id="jwt")
    db.commit()

    return JSONResponse({
        "access_token": token,
        "token_type":   "bearer",
        "expires_in":   _jwt_ttl_seconds(),
    })


@router.get("/api/v1/auth/api-keys")
def list_api_keys_endpoint(request: Request, db: Session = Depends(get_db)):
    """List API keys for the current user (no secrets returned)."""
    current = get_current_user(request, db)
    if not current:
        return JSONResponse({"error": "Unauthenticated"}, status_code=401)

    from packages.core.auth.jwt_service import list_api_keys
    return JSONResponse({"api_keys": list_api_keys(db, current.id)})


@router.post("/api/v1/auth/api-keys")
async def create_api_key_endpoint(request: Request, db: Session = Depends(get_db)):
    """
    Create a new API key for the current user.
    Body (JSON or form): name, expires_in_days (optional, 0=never)
    Returns the raw key — shown only once.
    """
    current = get_current_user(request, db)
    if not current:
        return JSONResponse({"error": "Unauthenticated"}, status_code=401)

    try:
        body = await request.json()
    except Exception:
        form = await request.form()
        body = dict(form)

    name = str(body.get("name") or "API Key")[:100]
    from core.api_helpers import body_int
    expires_in_days = body_int(body.get("expires_in_days"))

    from datetime import timedelta
    expires_at = None
    if expires_in_days > 0:
        expires_at = utcnow() + timedelta(days=expires_in_days)

    from packages.core.auth.jwt_service import create_api_key
    key_info, raw_key = create_api_key(db, current.id, name, expires_at)

    log_action(db, current, "created", f"API key created: {name}",
               entity_type="api_key", entity_id=str(key_info["id"]))
    db.commit()

    return JSONResponse({
        "api_key":    raw_key,   # shown only once
        "key_info":   key_info,
        "warning":    "Store this key securely — it will not be shown again.",
    }, status_code=201)


@router.delete("/api/v1/auth/api-keys/{key_id}")
def revoke_api_key_endpoint(
    request: Request,
    key_id: int,
    db: Session = Depends(get_db),
):
    """Revoke (soft-delete) an API key."""
    current = get_current_user(request, db)
    if not current:
        return JSONResponse({"error": "Unauthenticated"}, status_code=401)

    # Admin can revoke any key; user can only revoke their own
    user_id = current.id if current.role != "admin" else None

    from sqlalchemy import text
    if user_id:
        result = db.execute(text(
            "UPDATE api_keys SET is_active = false WHERE id = :kid AND user_id = :uid"
        ), {"kid": key_id, "uid": user_id})
    else:
        result = db.execute(text(
            "UPDATE api_keys SET is_active = false WHERE id = :kid"
        ), {"kid": key_id})
    db.commit()

    if result.rowcount == 0:
        return JSONResponse({"error": "Key not found or not owned by you"}, status_code=404)

    log_action(db, current, "revoked", f"API key revoked: id={key_id}",
               entity_type="api_key", entity_id=str(key_id))
    db.commit()
    return JSONResponse({"ok": True, "key_id": key_id})
