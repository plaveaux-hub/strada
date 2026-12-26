"""
core/database.py — Database access shim (F18 DatabaseAdapter).

Thin layer over packages.core.database.provider.StorageProvider.
All existing "from core.database import ..." calls work unchanged.
Swap SQLite → PostgreSQL by changing db_url in packages/core/config/settings.py only.
"""

import os
from typing import Generator

from sqlalchemy.orm import Session
from packages.core.database.provider import get_storage as _get_storage
from core.models import Base  # noqa: F401


# ── DB_DIR — SQLite filesystem path (no-op for PostgreSQL) ───────────────────
def _resolve_db_dir() -> str:
    try:
        from packages.core.config import get_config
        db_url = get_config().db_url
    except Exception:
        db_url = ""
    if "sqlite:///" in db_url:
        path = db_url.split("sqlite:///", 1)[1]
        return os.path.dirname(os.path.abspath(path))
    return os.path.join(os.path.dirname(os.path.dirname(__file__)), "db")


DB_DIR: str = _resolve_db_dir()


# ── get_db — FastAPI dependency ───────────────────────────────────────────────
def get_db() -> Generator[Session, None, None]:
    """
    FastAPI dependency: yields a database session.
    Caller is responsible for commit; session is closed in finally block.
    """
    storage = _get_storage()
    storage._ensure_engine()
    db = storage._session_factory()
    try:
        yield db
    finally:
        db.close()


# ── init_database — schema creation ──────────────────────────────────────────
def init_database() -> None:
    """Create all tables. Used at startup and in migrations."""
    # A table is created only if its model is imported: these live outside core.models
    import packages.task_manager.models.task_models  # noqa: F401
    _get_storage().init_schema(Base)


# ── engine — direct access for migrations and introspection ──────────────────
class _EngineProxy:
    """Lazy proxy to the SQLAlchemy engine — evaluated on first access."""
    def __getattr__(self, name):
        return getattr(_get_storage().get_engine(), name)

    def __repr__(self):
        return repr(_get_storage().get_engine())


engine = _EngineProxy()


# ── SessionLocal — raw session factory (backward compat) ─────────────────────
class _SessionLocalProxy:
    """
    Callable proxy: SessionLocal() returns a new Session.
    Mirrors the sqlalchemy.orm.sessionmaker interface expected by callers.
    """
    def __call__(self) -> Session:
        storage = _get_storage()
        storage._ensure_engine()
        return storage._session_factory()

    def __repr__(self):
        return "<SessionLocalProxy>"


SessionLocal = _SessionLocalProxy()

# Session events that flag LLM calls made while holding the SQLite write lock.
import core.write_lock_guard  # noqa: E402,F401
