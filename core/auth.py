"""
Authentication and audit logging utilities for STRADA.

Uses cookie-based sessions with Argon2id password hashing (argon2-cffi).
Legacy SHA-256 hashes are still verified transparently (backward compat).
"""
from core.timeutil import utcnow

import logging
import secrets

from fastapi import Request, Response
from sqlalchemy.orm import Session

from core.models import User, AuditLog

# ──────────────────────────────────────────────
# Password hashing (Argon2id — delegates to packages.core)
# Legacy SHA-256 hashes are still verified transparently
# ──────────────────────────────────────────────

from packages.core.auth.passwords import (
    hash_password,    # noqa: F401
    verify_password,  # noqa: F401
    needs_rehash,     # noqa: F401
)


# ──────────────────────────────────────────────
# Session management — DB-backed
# ──────────────────────────────────────────────
#
# Security model (30 Nov 2026, after "the frontend opened without asking for my login"):
# - the cookie is a browser-session cookie (no Max-Age): closing the browser ends it;
# - idle timeout: a session unused for STRADA_SESSION_IDLE_MINUTES (default 30) expires; every
#   authenticated request slides it, up to
# - an absolute lifetime of STRADA_SESSION_MAX_HOURS (default 12) after login;
# - every session is revoked when the server starts (STRADA_KEEP_SESSIONS_ON_RESTART=1 keeps them,
#   for a server deployment that restarts often);
# - changing or resetting a password revokes the other sessions of that user.
# The database keeps the SHA-256 of the cookie value only (REC-03).

SESSION_COOKIE = "strada_session"
logger = logging.getLogger("strada.auth")
SLIDE_EVERY_SECONDS = 60          # write the sliding expiry at most once a minute per session


def _env_int(name: str, default: int, lo: int, hi: int) -> int:
    import os
    try:
        v = int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, v))


def session_idle_minutes() -> int:
    return _env_int("STRADA_SESSION_IDLE_MINUTES", 30, 5, 24 * 60)


def session_max_hours() -> int:
    return _env_int("STRADA_SESSION_MAX_HOURS", 12, 1, 24 * 30)


def _get_engine():
    """Lazy import to avoid circular dependency at module load time."""
    from core.database import engine
    return engine


def session_key(token: str) -> str:
    """What the database keeps for a session: the SHA-256 of the cookie value, never the value.
    A copy of the database then gives no usable session (ISO 25010 audit, REC-03)."""
    import hashlib
    return hashlib.sha256((token or "").encode()).hexdigest()


def create_session(user_id: int) -> str:
    """Create a new session and return the token (idle expiry, capped by the absolute lifetime)."""
    from datetime import timedelta
    from sqlalchemy import text
    token = secrets.token_urlsafe(32)
    now = utcnow()
    max_at = now + timedelta(hours=session_max_hours())
    expires = min(now + timedelta(minutes=session_idle_minutes()), max_at)
    with _get_engine().connect() as conn:
        conn.execute(
            text("INSERT INTO db_sessions (token, user_id, expires_at, max_expires_at) "
                 "VALUES (:t, :u, :e, :m)"),
            {"t": session_key(token), "u": user_id, "e": expires.isoformat(), "m": max_at.isoformat()},
        )
        conn.commit()
    return token


def _as_dt(v):
    from datetime import datetime
    if v is None or isinstance(v, datetime):
        return v
    try:
        return datetime.fromisoformat(str(v).replace("Z", "").split("+")[0])
    except ValueError:
        return None


def _slide_session(conn, key: str, new_exp, max_at) -> None:
    """Move the idle expiry. When the database is busy (a corpus run is writing) the session stays valid as it is:
    the next request moves it. Failing here used to send a signed-in user back to the login page."""
    from sqlalchemy import text
    try:
        conn.execute(text("UPDATE db_sessions SET expires_at = :e, max_expires_at = :m WHERE token = :t"),
                     {"e": new_exp.isoformat(), "m": max_at.isoformat(), "t": key})
        conn.commit()
    except Exception as _e:
        logger.debug("session expiry not moved: %s", _e)


def get_session_user_id(token: str) -> int | None:
    """Return user_id for a valid, non-expired token, and slide its idle expiry; None otherwise."""
    from datetime import timedelta
    from sqlalchemy import text
    if not token:
        return None
    key, now = session_key(token), utcnow()
    try:
        with _get_engine().connect() as conn:
            row = conn.execute(
                text("""
                    SELECT user_id, expires_at, max_expires_at FROM db_sessions
                    WHERE token = :t
                      AND expires_at > :now
                      AND (max_expires_at IS NULL OR max_expires_at > :now)
                """),
                {"t": key, "now": now.isoformat()},
            ).fetchone()
            if not row:
                return None
            exp, max_at = _as_dt(row[1]), _as_dt(row[2])
            new_exp = now + timedelta(minutes=session_idle_minutes())
            if max_at is None:                       # a session created before the idle timeout existed
                max_at = now + timedelta(hours=session_max_hours())
            new_exp = min(new_exp, max_at)
            if exp is None or (new_exp - exp).total_seconds() >= SLIDE_EVERY_SECONDS:
                _slide_session(conn, key, new_exp, max_at)
        return row[0]
    except Exception as _e:
        logger.debug("get_session: DB lookup failed: %s", _e)
        return None


def destroy_session(token: str) -> None:
    """Delete a session token from the DB."""
    from sqlalchemy import text
    try:
        with _get_engine().connect() as conn:
            conn.execute(text("DELETE FROM db_sessions WHERE token = :t"), {"t": session_key(token)})
            conn.commit()
    except Exception as _e:
        logger.debug("destroy_session: could not delete token from DB: %s", _e)


def revoke_user_sessions(user_id: int, keep_token: str | None = None) -> int:
    """Revoke every session of a user (password changed or reset), except the one making the change."""
    from sqlalchemy import text
    try:
        with _get_engine().connect() as conn:
            if keep_token:
                r = conn.execute(text("DELETE FROM db_sessions WHERE user_id = :u AND token <> :t"),
                                 {"u": user_id, "t": session_key(keep_token)})
            else:
                r = conn.execute(text("DELETE FROM db_sessions WHERE user_id = :u"), {"u": user_id})
            conn.commit()
            return r.rowcount
    except Exception as _e:
        logger.warning("revoke_user_sessions failed for user %s: %s", user_id, _e)
        return 0


def cleanup_expired_sessions() -> int:
    """Delete expired sessions. Returns count deleted."""
    from sqlalchemy import text
    try:
        with _get_engine().connect() as conn:
            result = conn.execute(
                text("DELETE FROM db_sessions WHERE expires_at <= :now "
                     "OR (max_expires_at IS NOT NULL AND max_expires_at <= :now)"),
                {"now": utcnow().isoformat()},
            )
            conn.commit()
            return result.rowcount
    except Exception as _e:
        logger.debug("cleanup_expired_sessions: failed: %s", _e)
        return 0


def revoke_sessions_at_startup() -> int:
    """Called at startup: every session ends with the server, unless STRADA_KEEP_SESSIONS_ON_RESTART=1."""
    import os
    from sqlalchemy import text
    if os.environ.get("STRADA_KEEP_SESSIONS_ON_RESTART", "").lower() in ("1", "true", "yes"):
        return cleanup_expired_sessions()
    try:
        with _get_engine().connect() as conn:
            result = conn.execute(text("DELETE FROM db_sessions"))
            conn.commit()
            return result.rowcount
    except Exception as _e:
        logger.warning("revoke_sessions_at_startup failed: %s", _e)
        return 0


def set_session_cookie(response: Response, token: str):
    import os
    # secure=True enforces HTTPS-only transmission.
    # Set STRADA_INSECURE_COOKIES=1 only for local HTTP development.
    secure = os.environ.get("STRADA_INSECURE_COOKIES", "").lower() not in ("1", "true")
    response.set_cookie(
        SESSION_COOKIE, token,
        httponly=True,
        samesite="strict",
        secure=secure,
        # no max_age: a browser-session cookie; the server enforces the idle and absolute limits
    )


def clear_session_cookie(response: Response):
    response.delete_cookie(SESSION_COOKIE)


# ──────────────────────────────────────────────
# Request user resolution
# ──────────────────────────────────────────────

def get_user_by_id(db, user_id: int):
    """Fetch a user by ID — used by i18n middleware."""
    if not user_id or not db:
        return None
    try:
        return db.query(User).filter(User.id == user_id, User.active == True).first()
    except Exception as _e:
        logger.debug("get_user_by_id: DB query failed for user %s: %s", user_id, _e)
        return None


def get_current_user(request: Request, db: Session) -> User | None:
    """Resolve the currently logged-in user from the session cookie."""
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    user_id = get_session_user_id(token)
    if not user_id:
        return None
    user = db.get(User, user_id)
    if user and user.active:
        return user
    return None


# ──────────────────────────────────────────────
# Audit logging helper
# ──────────────────────────────────────────────

def log_action(
    db: Session,
    user: User,
    action: str,
    description: str,
    entity_type: str = None,
    entity_id: str = None,
    project_id: int = None,
):
    """Write an immutable audit log entry."""
    entry = AuditLog(
        user_id=user.id,
        timestamp=utcnow(),
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        project_id=project_id,
        description=description,
    )
    db.add(entry)
    # Don't commit here — caller manages the transaction


# ──────────────────────────────────────────────
# Bootstrap: create default admin if no users exist
# ──────────────────────────────────────────────

BUILTIN_ADMIN_PASSWORD = "strada2026"
MIN_PASSWORD_LENGTH = 10
# Paths a user who must change their password may still reach.
PASSWORD_CHANGE_ALLOWED = ("/profile", "/logout", "/static", "/health", "/api/theme")


def ensure_admin_exists(db: Session):
    """Create the first admin if the users table is empty, and flag any account that still uses the
    built-in default password so that it must be changed at the next login."""
    from packages.core.config.settings import get_config
    cfg = get_config()
    count = db.query(User).count()
    if count == 0:
        configured = cfg.default_admin_password
        admin = User(
            username=cfg.default_admin_username,
            display_name=cfg.default_admin_display_name,
            password_hash=hash_password(configured or BUILTIN_ADMIN_PASSWORD),
            role="admin",
            active=True,
            must_change_password=not configured,
        )
        db.add(admin)
        db.commit()
        _auth_log = logging.getLogger("strada.auth")
        if configured:
            _auth_log.info("Admin user created from STRADA_ADMIN_PASSWORD")
        else:
            _auth_log.warning("Default admin created with the built-in password: it must be changed at first login "
                              "(or set STRADA_ADMIN_PASSWORD before the first start)")
        return
    # Installations created before m093: an admin still on the built-in password is flagged once.
    try:
        for u in db.query(User).filter(User.role == "admin", User.must_change_password == False).all():  # noqa: E712
            if verify_password(BUILTIN_ADMIN_PASSWORD, u.password_hash):
                u.must_change_password = True
        db.commit()
    except Exception:
        db.rollback()


def password_change_required(user, path: str) -> bool:
    """True when the request must be refused until the user has changed their password."""
    if not getattr(user, "must_change_password", False):
        return False
    return not any(path == p or path.startswith(p + "/") for p in PASSWORD_CHANGE_ALLOWED)


# ──────────────────────────────────────────────
# GAP-03 — Scope enforcement helper
# ──────────────────────────────────────────────

def get_user_scope(db, user, project_id: int) -> dict:
    """
    Return the effective scope for a user on a project.

    Returns:
        {
          "full":   True  — no scope rows → unrestricted (backward compat)
          "rows":   list of ProjectMemberScope dicts
          "nodes":  set of dc_anchor scope values (str)  — for quick lookup
          "access": dict[scope_value, access_level]       — "view"/"propose"/"edit"
        }

    Rules:
      - admin role always gets full scope regardless of scope rows.
      - Members with no scope rows get full scope (backward compat).
      - Members with ≥1 scope rows are restricted to those values.
    """
    from core.models import ProjectMemberScope
    if user is None:
        return {"full": False, "rows": [], "nodes": set(), "access": {}}

    if getattr(user, "role", None) == "admin":
        return {"full": True, "rows": [], "nodes": set(), "access": {}}

    rows = (
        db.query(ProjectMemberScope)
        .filter(
            ProjectMemberScope.project_id == project_id,
            ProjectMemberScope.user_id    == user.id,
        )
        .all()
    )

    if not rows:
        return {"full": True, "rows": [], "nodes": set(), "access": {}}

    nodes  = {r.scope_value for r in rows if r.scope_type == "dc_anchor"}
    access = {r.scope_value: r.access_level for r in rows if r.scope_type == "dc_anchor"}
    return {
        "full":   False,
        "rows":   rows,
        "nodes":  nodes,
        "access": access,
    }


def check_node_write(scope: dict, node_id_or_code: str) -> str:
    """
    Return the effective write level for a node given the user scope.

    Returns:
        "edit"    — full write access
        "propose" — write generates PendingIndicatorUpdate instead of direct write
        "view"    — read-only, must raise 403 on write attempts
    """
    if scope["full"]:
        return "edit"
    val = str(node_id_or_code)
    if val not in scope["nodes"]:
        return "view"   # out-of-scope → read-only
    return scope["access"].get(val, "view")


# ──────────────────────────────────────────────
# Sidebar context helper
# ──────────────────────────────────────────────
# ──────────────────────────────────────────────
# Collaboration — Centralised project access helpers (v0.36)
# ──────────────────────────────────────────────

def get_project_role(db: Session, user, project_id: int) -> str | None:
    """
    Returns the user's effective role on a project.

    Priority rules:
      1. STRADA admin (user.role == 'admin') → always 'admin', no DB query
      2. ProjectMember record found → the member's role
      3. No record → None (no access)

    Returns:
        'admin' | 'analyst' | 'readonly' | None
    """
    if user is None:
        return None
    if getattr(user, "role", None) == "admin":
        return "admin"
    from core.models import ProjectMember
    member = (
        db.query(ProjectMember)
        .filter(
            ProjectMember.project_id == project_id,
            ProjectMember.user_id == user.id,
        )
        .first()
    )
    return member.role if member else None


def require_project_access(
    user,
    project_id: int,
    db: Session,
    min_role: str = "readonly",
) -> str:
    """
    Checks that the user has access to the project with a minimum role.
    Raises HTTPException 403 if not authorised.

    Role hierarchy: admin > analyst > readonly

    Returns:
        The user's effective role (str)

    Raises:
        HTTPException(403) if no access or insufficient role
    """
    from fastapi import HTTPException
    # semantic_engineer sits between analyst and readonly:
    # full autonomy on vocabulary/LLM quality, read-only on decisions & matrices
    ROLE_ORDER = {"admin": 4, "analyst": 3, "semantic_engineer": 2, "readonly": 1}

    role = get_project_role(db, user, project_id)
    if role is None:
        raise HTTPException(status_code=403, detail="Access to this project is not authorised.")
    if ROLE_ORDER.get(role, 0) < ROLE_ORDER.get(min_role, 1):
        raise HTTPException(
            status_code=403,
            detail=f"Role '{role}' is insufficient — '{min_role}' required.",
        )
    return role


# ── Central project route guard ──────────────────────────────────────────────
# Single enforcement point for every URL that carries /projects/{id}: called by the
# auth middleware before any route runs. Routes may add finer checks; none may be laxer.

import re as _re

_PROJECT_PATH_RE = _re.compile(r"/projects/(\d+)(?:/|$)")
_MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_WRITE_ROLES = frozenset({"admin", "analyst"})
# Writes any member may do (their own notifications / read markers).
_MEMBER_WRITE_SUFFIXES = ("/mark-read",)
# Areas a semantic engineer may write (vocabulary and signal-quality calibration): whole path
# segments, not substrings — "/glossary-export" or "/vocabulary-x" do not qualify (REC-13).
_SEMANTIC_SEGMENTS = frozenset({"glossary", "lexicon", "skos", "skos-mappings", "vocab",
                                "signal-quality", "calibration"})
# Alignment work a semantic engineer may also do (S1 of the semantic-engineer review): mapping the organisation's
# capabilities onto DOM (DC mappings, native DCs and their anchors) and putting a signal on the right anchor or
# native — never validating, rejecting or deciding. Matched on the path after /projects/{id}/.
_SEMANTIC_ALIGNMENT_RE = _re.compile(
    r"^(dc-matrix/mappings(/\d+(/arbitrate)?)?"
    r"|whatif/natives(/\d+/(unmap|delete))?"
    r"|documents/signals/\d+/(convert-to-native|convert-to-dc-signal|re-anchor|anchor-check/keep)"
    r"|documents/analysis/\d+/anchor-check"
    r"|reference-proposals(/export|/\d+/(share|submit|opinion|messages(/\d+/remove)?))?)$")
# What the designated CDO of a project may do whatever their role (journey review RC1): sign a case, record the
# ExCom decision, authorise the AI Policy Profile, and run the cadenced reviews.
_CDO_RE = _re.compile(r"^(decisions/\d+/(validate|excom-decision)|decisions/admin/ai-policy"
                      r"|reference-proposals/\d+/cdo"
                      r"|reviews(/\d+/(snapshot|publish|generate-narrative))?)$")
ALIGNMENT_ROLES = frozenset({"admin", "analyst", "semantic_engineer"})
# Project-level lifecycle actions.
_PROJECT_ADMIN_ACTIONS = ("archive", "unarchive", "clone", "edit", "members", "settings")
_STRADA_ADMIN_ACTIONS = ("delete",)


# Global (non-project) areas: who may write. Reads are open to any signed-in user; routes keep
# their own finer rules (term ownership, admin-only imports, ...).
_GLOBAL_WRITE_RULES = (
    # (path prefixes, global roles allowed to write)
    (("/glossary", "/api/v1/glossary"), frozenset({"admin", "analyst", "semantic_engineer"})),
    (("/document-types", "/api/v1/document-types"), frozenset({"admin", "analyst"})),
    (("/projects/new", "/projects/import-zip", "/api/v1/projects", "/api/v1/onboarding"),
     frozenset({"admin", "analyst"})),
)
# Personal actions inside those areas that any signed-in user may do.
_GLOBAL_PERSONAL_SEGMENTS = ("/notifications", "/comment")


def can_create_project(user) -> bool:
    """Same rule for the button, the form and the action: _GLOBAL_WRITE_RULES."""
    return _global_write_guard(user, "POST", "/projects/new") is None


def _global_write_guard(user, method: str, path: str):
    if method.upper() not in _MUTATING_METHODS:
        return None
    for prefixes, roles in _GLOBAL_WRITE_RULES:
        if any(path == p or path.startswith(p + "/") for p in prefixes):
            if any(seg in path for seg in _GLOBAL_PERSONAL_SEGMENTS):
                return None
            if getattr(user, "role", None) in roles:
                return None
            return 403, "Insufficient role for this action"
    return None


def _project_exists(db: Session, project_id: int) -> bool:
    from core.models import Project
    return db.query(Project.id).filter(Project.id == project_id).first() is not None


def project_role_on_path(db: Session, user, path: str) -> str | None:
    """The role of the user on the project an address names; None outside a project."""
    m = _PROJECT_PATH_RE.search(path)
    return get_project_role(db, user, int(m.group(1))) if m and user is not None else None


def menu_state(db: Session, user, request) -> None:
    """What the menu of a project page needs, worked out once per request: the role on the project, what is unread."""
    request.state.project_role = project_role_on_path(db, user, request.url.path)
    if request.method == "GET" and request.state.project_role:
        request.state.unread = get_unread_notification_count(db, user.id, request.url.path)


def project_route_guard(db: Session, user, method: str, path: str):
    """Return None when the request may proceed, else (status_code, message).

    Rules for a path containing /projects/{id}:
      * no role on the project            -> 403, whatever the method
      * read methods                      -> any member
      * /projects/{id}/delete             -> STRADA admin only
      * archive, clone, edit, members, settings -> project admin
      * vocabulary / calibration areas    -> admin, analyst or semantic engineer
      * every other write                 -> admin or analyst
    """
    m = _PROJECT_PATH_RE.search(path)
    if m is None:
        return _global_write_guard(user, method, path)
    project_id = int(m.group(1))
    role = get_project_role(db, user, project_id)
    if role is None:
        return 403, "No access to this project"
    # A STRADA admin has a role on every id, existing or not: refuse unknown projects here
    # rather than let a route fail on a foreign key.
    if getattr(user, "role", None) == "admin" and not _project_exists(db, project_id):
        return 404, "Project not found"
    if method.upper() not in _MUTATING_METHODS:
        return None
    rest = path[m.end():].strip("/")
    first = rest.split("/", 1)[0]
    if rest in _STRADA_ADMIN_ACTIONS:
        return None if getattr(user, "role", None) == "admin" else (403, "STRADA admin role required")
    if first in _PROJECT_ADMIN_ACTIONS:
        return None if role == "admin" else (403, "Project admin role required")
    if path.endswith(_MEMBER_WRITE_SUFFIXES):
        return None
    if role in _WRITE_ROLES:
        return None
    if role == "semantic_engineer" and (_SEMANTIC_SEGMENTS.intersection(path.strip("/").split("/"))
                                        or _SEMANTIC_ALIGNMENT_RE.match(rest)):
        return None
    if _CDO_RE.match(rest) and is_project_cdo(db, user, project_id):
        return None
    return 403, "Insufficient role for this action"


def is_project_cdo(db: Session, user, project_id: int) -> bool:
    """Is this user a designated CDO of the project?"""
    from core.models import ProjectMember
    return user is not None and db.query(ProjectMember.user_id).filter(
        ProjectMember.project_id == project_id, ProjectMember.user_id == user.id,
        ProjectMember.is_cdo.is_(True)).first() is not None


def can_align(db: Session, user, project_id: int) -> bool:
    """May this user map capabilities onto DOM and (re-)anchor signals on this project? Analysts, project admins,
    STRADA admins and semantic engineers (S1 of the semantic-engineer review)."""
    return bool(user) and (getattr(user, "role", "") == "admin"
                           or get_project_role(db, user, project_id) in ALIGNMENT_ROLES)


def is_project_admin(user, project_id: int, db: Session) -> bool:
    """Shortcut: True when the user is a STRADA admin or an admin of this project."""
    return get_project_role(db, user, project_id) == "admin"


def notify_project(
    db: Session,
    project_id: int,
    sender_id: int | None,
    recipient_ids: list[int],
    type: str,
    object_type: str | None = None,
    object_id: str | None = None,
    message: str | None = None,
) -> int:
    """
    Creates inter-analyst notifications for a list of recipients.
    Filtre automatiquement les non-membres du projet.
    Automatically excludes the sender (no self-notification).

    Returns:
        Number of notifications created
    """
    from core.models import ProjectNotification, ProjectMember

    # Filter: only notify actual project members
    member_ids = {
        m.user_id for m in db.query(ProjectMember).filter(
            ProjectMember.project_id == project_id,
            ProjectMember.user_id.in_(recipient_ids),
        ).all()
    }

    count = 0
    for uid in recipient_ids:
        if uid == sender_id:
            continue
        if uid not in member_ids:
            continue  # Not a member: no notification
        db.add(ProjectNotification(
            project_id=project_id,
            recipient_id=uid,
            sender_id=sender_id,
            type=type,
            object_type=object_type,
            object_id=str(object_id) if object_id else None,
            message=message,
            created_at=utcnow(),
        ))
        count += 1
    return count


def get_unread_notification_count(db: Session, user_id: int, path: str = "") -> int:
    """Return the number of unread notifications of a user — on the project a path names, when it names one."""
    from core.models import ProjectNotification
    try:
        q = db.query(ProjectNotification).filter(ProjectNotification.recipient_id == user_id,
                                                 ProjectNotification.read_at.is_(None))
        m = _PROJECT_PATH_RE.search(path)
        return (q.filter(ProjectNotification.project_id == int(m.group(1))) if m else q).count()
    except Exception as _e:
        logger.debug("get_unread_notification_count: failed for user %s: %s", user_id, _e)
        return 0


def get_sidebar_context(db: Session, project_id: int):
    """Return sidebar context dict for project-scoped templates."""
    from core.models import Project, ProjectNode, DOMActivation
    project = db.get(Project, project_id)
    if not project:
        return {}
    counts = {}
    for level in ["business_target", "critical_capability", "business_process", "realization"]:
        counts[level] = db.query(ProjectNode).filter(
            ProjectNode.project_id == project_id,
            ProjectNode.level == level,
        ).count()
    dom_count = db.query(DOMActivation).filter(
        DOMActivation.project_id == project_id,
        DOMActivation.active == True,
    ).count()
    from packages.core import __version__ as _v
    from packages.projects.services.setup_service import cdo_names
    return {
        "project_cdos":   cdo_names(db, project_id),
        "project":        project,
        "counts":         counts,
        "dom_count":      dom_count,
        "strada_version": _v,
    }


def get_sidebar_context_for_user(
    db: Session,
    project_id: int,
    user_id: int,
    user=None,
) -> dict:
    """
    Variante de get_sidebar_context qui inclut unread_count correct pour l'utilisateur,
    plus user_project_role and is_writer for role guards in templates.

    Optional `user` parameter: the full User object. If absent, loaded from the DB.
    """
    from core.models import User as _U
    ctx = get_sidebar_context(db, project_id)
    ctx["unread_count"] = get_unread_notification_count(db, user_id)

    # Load user if not provided
    _user = user
    if _user is None:
        _user = db.get(_U, user_id)

    _upr = get_project_role(db, _user, project_id) if _user else None
    ctx["user_project_role"] = _upr
    ctx["user_is_cdo"] = is_project_cdo(db, _user, project_id)
    ctx["is_writer"] = (
        _upr in ("admin", "analyst")
        or getattr(_user, "role", "") == "admin"
    ) if _user else False

    return ctx
