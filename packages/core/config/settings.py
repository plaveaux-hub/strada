"""
Centralized configuration for STRADA.

Consolidates all constants, enums, and settings that were previously
scattered across models.py, auth.py, and individual route files.
"""

import os
from dataclasses import dataclass
from typing import Optional


# ══════════════════════════════════════════════
# Domain Constants
# ══════════════════════════════════════════════

STRADA_LEVELS = ("business_target", "critical_capability", "business_process", "realization")


USER_ROLES = ("admin", "analyst", "viewer")

GLOSSARY_LANGUAGES = ("en", "fr", "nl", "de", "es", "it", "pt")
GLOSSARY_STATUSES = ("draft", "validated", "archived")

IMPACT_VALUES = ("critical", "highly_significant", "significant", "some_value", "no_value")
COMMITMENT_LEVELS = ("leading", "on_par", "basic", "na")
FULFILLMENT_LEVELS = ("100", "75", "50", "25", "0")

ACTIVATION_DRIVERS = ("opportunity", "sensitivity", "baseline")

DOCUMENT_TYPES = (
    "strategic_plan", "governance_charter", "architecture_document",
    "process_map", "audit_report", "policy", "capability_model",
    "organization_chart", "kpi_framework", "budget_document",
    "meeting_minutes", "presentation", "other",
)

DOCUMENT_STATUSES = ("uploaded", "parsing", "parsed", "error")

RELATION_TYPES = (
    "broader", "narrower", "related", "synonym",
    "abbreviation_of", "has_abbreviation",
    "part_of", "has_part",
    "defined_by", "defines",
    "used_in", "uses",
)

EVIDENCE_ENTITY_TYPES = ("business_target", "critical_capability", "business_process", "dom_capability")
EVIDENCE_SOURCES = ("ai_extracted", "analyst_tagged")

CONFIDENCE_LEVELS = ("high", "medium", "low")
PROPOSAL_STATUSES = ("proposed", "validated", "amended", "rejected")
REVIEW_DECISIONS = ("validated", "amended", "rejected")

HISTORY_ACTIONS = (
    "created", "updated", "status_changed", "definition_changed",
    "owner_changed", "relation_added", "relation_removed", "restored",
)

NOTIFICATION_TYPES = (
    "validation_requested", "validation_complete", "comment_added",
    "suggestion_received", "term_updated", "mention",
)

COMMENT_TYPES = ("comment", "suggestion", "question", "approval", "rejection")


# ══════════════════════════════════════════════
# Application Configuration
# ══════════════════════════════════════════════

DEFAULT_TENANT_ID = "default"


@dataclass
class StradaConfig:
    """
    Application-wide configuration.

    Reads from environment variables with sensible defaults for local development.
    All modules should use get_config() to access settings.
    """

    # Database
    db_dir: str = ""
    db_filename: str = "strada.db"
    db_url: Optional[str] = None  # Override for PostgreSQL, etc.
    db_echo: bool = False
    db_schema: str = "strada"     # PostgreSQL schema name (default: strada, not public)

    # PostgreSQL connection pool (DB-03)
    # These are ignored for SQLite (which uses NullPool).
    db_pool_size: int = 10        # number of persistent connections kept open
    db_pool_max_overflow: int = 20 # extra connections allowed above pool_size
    db_pool_recycle: int = 1800   # recycle connections after N seconds (30 min)
    db_pool_pre_ping: bool = True  # issue SELECT 1 before checkout to detect stale connections

    # Server
    host: str = "127.0.0.1"
    port: int = 8000

    # Security
    session_max_age: int = 86400 * 7  # 7 days in seconds
    session_cookie_name: str = "strada_session"

    # Multi-tenancy
    tenant_id: str = DEFAULT_TENANT_ID
    multi_tenant: bool = False

    # Paths
    base_dir: str = ""
    data_dir: str = ""
    owl_filename: str = "dom-v2_1-complete.owl"

    # Admin bootstrap
    default_admin_username: str = "admin"
    default_admin_password: str = ""       # resolved at runtime from env
    default_admin_display_name: str = "Administrator"

    # Version
    version: str = ""  # set at init time from packages.core.__version__

    app_title: str = "STRADA-DOM"

    def __post_init__(self):
        # Populate version from the single source of truth
        if not self.version:
            from packages.core import __version__
            self.version = __version__
        if not self.base_dir:
            # Default: project root (two levels up from packages/core/config/)
            self.base_dir = os.path.dirname(
                os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            )
        if not self.db_dir:
            self.db_dir = os.path.join(self.base_dir, "db")
        if not self.data_dir:
            self.data_dir = os.path.join(self.base_dir, "data")
        if not self.db_url:
            os.makedirs(self.db_dir, exist_ok=True)
            db_path = os.path.join(self.db_dir, self.db_filename)
            self.db_url = f"sqlite:///{db_path}"

    @property
    def owl_path(self) -> str:
        return os.path.join(self.data_dir, self.owl_filename)


# ── Singleton ──

_config: Optional[StradaConfig] = None


def get_config() -> StradaConfig:
    """Return the global application config (lazy-initialized)."""
    global _config
    if _config is None:
        import os
        admin_pwd = os.environ.get("STRADA_ADMIN_PASSWORD", "strada2026")
        _config = StradaConfig(
            db_echo=os.environ.get("STRADA_DB_ECHO", "").lower() in ("1", "true"),
            db_url=os.environ.get("STRADA_DB_URL") or None,
            db_schema=os.environ.get("STRADA_DB_SCHEMA", "strada"),
            db_pool_size=int(os.environ.get("STRADA_DB_POOL_SIZE", "10")),
            db_pool_max_overflow=int(os.environ.get("STRADA_DB_POOL_MAX_OVERFLOW", "20")),
            db_pool_recycle=int(os.environ.get("STRADA_DB_POOL_RECYCLE", "1800")),
            db_pool_pre_ping=os.environ.get("STRADA_DB_POOL_PRE_PING", "1").lower() not in ("0", "false"),
            host=os.environ.get("STRADA_HOST", "127.0.0.1"),
            port=int(os.environ.get("STRADA_PORT", "8000")),
            multi_tenant=os.environ.get("STRADA_MULTI_TENANT", "").lower() in ("1", "true"),
            default_admin_password=admin_pwd,
        )
    return _config


def reset_config():
    """Reset config singleton (used in tests)."""
    global _config
    _config = None
