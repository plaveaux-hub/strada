from core.timeutil import utcnow
import logging
from sqlalchemy import (
    Column, Integer, String, Text, DateTime,
    ForeignKey, Boolean, create_engine
)
from sqlalchemy.orm import relationship
from packages.core.models.base import Base

# ──────────────────────────────────────────────

def init_db(db_path: str = "db/piste.db"):
    engine = create_engine(f"sqlite:///{db_path}", echo=False)
    Base.metadata.create_all(engine)
    return engine


# ──────────────────────────────────────────────
# Users
# ──────────────────────────────────────────────

class User(Base):
    """Application user with role-based access."""
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, autoincrement=True)
    username = Column(String(100), unique=True, nullable=False)
    display_name = Column(String(200), nullable=False)
    password_hash = Column(String(256), nullable=False)
    role = Column(String(20), default="analyst")         # admin, analyst, viewer
    active = Column(Boolean, default=True)
    theme    = Column(String(20), default="dark")          # dark, light, high-contrast, blue, green
    language = Column(String(5),  default="en")           # UI language: en, fr (ISO 639-1)
    default_language = Column(String(5), default="en")   # ISO language code for glossary (deprecated — use language)
    created_at   = Column(DateTime, default=utcnow)
    # v0.38 — contact fields (m045)
    email        = Column(String(320), nullable=True)
    phone_office = Column(String(50),  nullable=True)
    phone_mobile = Column(String(50),  nullable=True)

    # E-mail digest (m074)
    email_digest_enabled   = Column(Boolean, default=True)
    email_digest_frequency = Column(String(20), default="daily")        # daily | weekly
    # m093 — set when the account still uses the built-in default password: every page but the
    # profile is refused until the password is changed.
    must_change_password = Column(Boolean, nullable=False, default=False)

    audit_logs = relationship("AuditLog", back_populates="user")

    def __repr__(self):
        return f"<User {self.username}>"


USER_ROLES = ("admin", "analyst", "semantic_engineer", "viewer")


class AppSettings(Base):
    """Application-wide settings (key-value store). Admin-only editable."""
    __tablename__ = "app_settings"

    key = Column(String(100), primary_key=True)
    tenant_id = Column(String(100), primary_key=True, default="default")
    value = Column(Text, nullable=False)
    category = Column(String(50), default="general")
    description = Column(Text, nullable=True)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)
    updated_by = Column(Integer, ForeignKey("users.id"), nullable=True, index=True)

    def __repr__(self):
        return f"<AppSettings {self.key}>"


from core.crypto_store import protect_secret_settings as _protect, is_secret_name as _is_secret  # noqa: E402

_protect(AppSettings)   # credential settings encrypted at rest (ISO 25010 audit, REC-03)


def get_setting(db, key: str, default: str = "", tenant_id: str = "default") -> str:
    """Get an application setting value."""
    s = db.get(AppSettings, (key, tenant_id))
    return s.value if s else default


def set_setting(db, key: str, value: str, user_id: int = None,
                tenant_id: str = "default", reason: str = None):
    """Set an application setting value and log the change for audit."""
    s = db.get(AppSettings, (key, tenant_id))
    old_value = s.value if s else None
    if s:
        s.value      = value
        s.updated_by = user_id
    else:
        s = AppSettings(key=key, value=value, updated_by=user_id, tenant_id=tenant_id)
        db.add(s)

    # WP12: write audit log entry (fail silently — never block the setting update). A savepoint keeps a
    # failed insert (table not created yet) from aborting the caller's transaction on PostgreSQL.
    try:
        with db.begin_nested():
            db.execute(
                __import__("sqlalchemy").text("""
                    INSERT INTO appsetting_log (key, old_value, new_value, changed_by, changed_at, reason, tenant_id)
                    VALUES (:key, :old, :new, :uid, :now, :reason, :tid)
                """),
                {
                    "key":    key,
                    # the change of a credential is logged, never its value
                    "old":    "*** REDACTED ***" if (old_value and _is_secret(key)) else old_value,
                    "new":    "*** REDACTED ***" if (value and _is_secret(key)) else value,
                    "uid":    user_id,
                    "now":    utcnow().isoformat(),       # TEXT column (m070)
                    "reason": reason,
                    "tid":    tenant_id,
                }
            )
    except Exception as _e:
        logging.getLogger("strada.settings").debug("appsetting_log not written: %s", _e)  # table may not exist yet


def slugify_project(name: str) -> str:
    """Convert project name to a safe directory name."""
    import re
    slug = name.strip().lower()
    slug = re.sub(r'[^a-z0-9]+', '_', slug)
    slug = slug.strip('_')[:40] or 'project'
    return slug


def get_project_upload_dir(db, project, base_key: str = "paths.document_upload_dir") -> str:
    """
    Return the upload directory for a project.

    Structure: {root_from_settings}/{project_name_slug}/
    Fallback:  {STRADA folder}/uploads/{project_name_slug}/ — or the former temporary-folder location when a
    project already stored its files there (installations from before v0.67).
    """
    import os
    root = get_setting(db, base_key, "").strip()
    slug = slugify_project(getattr(project, "name", str(getattr(project, "id", "project"))))
    path = os.path.join(root, slug) if root else _default_store(slug, "uploads", "strada_docstore")
    os.makedirs(path, exist_ok=True)
    return path


def _default_store(slug: str, folder: str, legacy_tmp: str) -> str:
    """{STRADA folder}/{folder}/{slug}, unless files of the project already live in the old temporary folder
    (the temporary folder is emptied by the operating system: new projects never go there)."""
    import os, tempfile
    legacy = os.path.join(tempfile.gettempdir(), legacy_tmp, slug)
    if os.path.isdir(legacy) and os.listdir(legacy):
        return legacy
    here = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(here, folder, slug)


def get_project_export_dir(db, project) -> str:
    """Return the export directory for a project."""
    import os
    root = get_setting(db, "paths.project_export_dir", "").strip()
    slug = slugify_project(getattr(project, "name", str(getattr(project, "id", "project"))))
    path = os.path.join(root, slug) if root else _default_store(slug, "exports", "strada_exports")
    os.makedirs(path, exist_ok=True)
    return path




# ──────────────────────────────────────────────
# Lexicon
# ──────────────────────────────────────────────

class LexiconEntry(Base):
    """
    DOM terminology lexicon.
    Two types: 'vocabulary' (term + definition) and 'acronym' (abbreviation + full form).
    Used for keyword highlighting and tooltip definitions across all screens.
    """
    __tablename__ = "lexicon_entries"

    id = Column(Integer, primary_key=True)
    entry_type = Column(String(20), nullable=False, default="vocabulary")  # vocabulary | acronym
    term = Column(String(200), nullable=False, unique=True)               # display name / keyword
    definition = Column(Text, default="")                                 # Definition text
    abbreviation = Column(String(30), default="")                          # for acronyms only
    full_form = Column(String(300), default="")                            # for acronyms only
    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)

    def __repr__(self):
        return f"<LexiconEntry {self.term}>"


# ──────────────────────────────────────────────
# Audit Log
# ──────────────────────────────────────────────

class AuditLog(Base):
    """
    Immutable log of all modifications performed in STRADA.
    Each entry records who did what, when, and on which entity.
    """
    __tablename__ = "audit_log"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    timestamp = Column(DateTime, default=utcnow, nullable=False)
    action = Column(String(30), nullable=False)          # created, updated, deleted, activated, deactivated, scored, login, logout, score_applied, score_kept, score_merged, score_rolled_back
    entity_type = Column(String(50))                     # project, node, activation, edge, user
    entity_id = Column(String(50))                       # ID of the affected entity
    project_id = Column(Integer, ForeignKey("projects.id"), nullable=True, index=True)
    description = Column(Text, nullable=False)           # Human-readable English description

    # ── Score Bridge audit fields ──────────────────────────────────────────
    score_before = Column(Integer, nullable=True)        # impact score before action (0-4 numeric)
    score_after = Column(Integer, nullable=True)         # impact score after action
    source_before = Column(String(20), nullable=True)    # manual / ai_applied / merged / none
    source_after = Column(String(20), nullable=True)
    proposal_id = Column(Integer, ForeignKey("score_proposals.id"), nullable=True, index=True)
    rollback_available = Column(Boolean, default=False)
    rolled_back_by = Column(Integer, ForeignKey("audit_log.id"), nullable=True)

    user = relationship("User", back_populates="audit_logs")

    def __repr__(self):
        return f"<AuditLog {self.timestamp}: {self.description}>"


# ══════════════════════════════════════════════
# DOCUMENT STORE & EVIDENCE CHAIN
# ══════════════════════════════════════════════

# ──────────────────────────────────────────────
# Project Documents
# ──────────────────────────────────────────────

# Legacy tuple kept for backward-compat references that have not yet been
# migrated to query DocumentTypeCatalog. New code should query the table.
DOCUMENT_TYPES = (
    "annual_report", "executive_committee", "strategic_document",
    "financial_statement", "performance_report", "project_charter",
    "meeting_minutes", "internal_communication", "operations_document",
    "it_architecture", "data_governance", "audit_report",
    "incident_report", "hr_document", "ot_industrial",
    "structured_data", "technical_standard", "contract",
    "regulatory_document", "market_intelligence",
)

DOCUMENT_STATUSES = ("uploaded", "parsing", "parsed", "error")

DOCUMENT_TYPE_ORIGINS = ("Internal", "Regulatory", "External")


