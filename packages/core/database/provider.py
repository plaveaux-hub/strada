"""
StorageProvider — Database abstraction for STRADA.

All data access must go through this provider. No module should import
SQLAlchemy engine or session factories directly.

This design allows:
- Swapping SQLite → PostgreSQL without touching domain code
- Adding tenant scoping transparently
- Mocking the database in tests
- Adding connection pooling, read replicas, etc.

Usage:
    from packages.core.database import get_storage

    storage = get_storage()

    # Context manager (preferred — auto-closes session)
    with storage.get_session() as db:
        user = db.get(User, 1)

    # FastAPI dependency (for route injection)
    @router.get("/items")
    def list_items(db: Session = Depends(get_storage().dependency())):
        ...
"""

from contextlib import contextmanager
from typing import Optional, Generator

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker, Session

from packages.core.config import get_config


class StorageProvider:
    """
    Central database abstraction.

    Encapsulates engine creation, session management, and schema operations.
    All STRADA modules access the database exclusively through this class.
    """

    def __init__(self, db_url: Optional[str] = None, echo: bool = False):
        """
        Initialize the storage provider.

        Args:
            db_url: SQLAlchemy connection string. If None, uses config default.
            echo: If True, log all SQL statements (development only).
        """
        cfg = get_config()
        self._db_url = db_url or cfg.db_url
        self._echo = echo or cfg.db_echo
        self._engine: Optional[Engine] = None
        self._session_factory: Optional[sessionmaker] = None

    def _ensure_engine(self) -> Engine:
        """Lazy-initialize the engine."""
        if self._engine is None:
            # NullPool for SQLite file DBs: no pooling, eliminates QueuePool exhaustion.
            # StaticPool for in-memory SQLite: all connections share the same DB instance,
            # which is required for create_all + session to see the same tables.
            from sqlalchemy.pool import NullPool, StaticPool

            is_memory = "/:memory:" in self._db_url
            if is_memory:
                connect_args = {"check_same_thread": False}
                extra = {"poolclass": StaticPool, "connect_args": connect_args}
            elif self._db_url.startswith("sqlite"):
                connect_args = {"check_same_thread": False}
                extra = {"poolclass": NullPool, "connect_args": connect_args}
            else:
                # DB-03: PostgreSQL connection pool
                # Parameters are read from config (overridable via env vars).
                _cfg = get_config()
                connect_args = {}
                extra = {
                    "pool_size":     _cfg.db_pool_size,
                    "max_overflow":  _cfg.db_pool_max_overflow,
                    "pool_recycle":  _cfg.db_pool_recycle,
                    "pool_pre_ping": _cfg.db_pool_pre_ping,
                    "connect_args":  connect_args,
                }
            self._engine = create_engine(
                self._db_url,
                echo=self._echo,
                **extra,
            )

            # PostgreSQL: create schema if needed and set search_path
            if not self._db_url.startswith("sqlite"):
                from packages.core.config import get_config as _gc
                _schema = _gc().db_schema
                @event.listens_for(self._engine, "connect")
                def _set_pg_schema(dbapi_conn, connection_record, _s=_schema):
                    cursor = dbapi_conn.cursor()
                    cursor.execute(f"CREATE SCHEMA IF NOT EXISTS {_s}")
                    cursor.execute(f"SET search_path TO {_s}")
                    dbapi_conn.commit()
                    cursor.close()

            # SQLite performance: enable WAL mode and foreign keys
            if self._db_url.startswith("sqlite"):
                @event.listens_for(self._engine, "connect")
                def _set_sqlite_pragma(dbapi_conn, connection_record):
                    cursor = dbapi_conn.cursor()
                    cursor.execute("PRAGMA journal_mode=WAL")
                    cursor.execute("PRAGMA busy_timeout=10000")   # 10 s before giving up
                    cursor.execute("PRAGMA foreign_keys=ON")
                    cursor.execute("PRAGMA synchronous=NORMAL")
                    cursor.close()

            self._session_factory = sessionmaker(bind=self._engine)

        return self._engine

    def get_engine(self) -> Engine:
        """
        Return the SQLAlchemy engine.

        Use only for schema operations (create_all, migrations).
        For data access, use get_session() instead.
        """
        return self._ensure_engine()

    @contextmanager
    def get_session(self) -> Generator[Session, None, None]:
        """
        Context manager that yields a database session.

        Automatically commits on success, rolls back on exception,
        and closes the session in all cases.

        Usage:
            with storage.get_session() as db:
                db.add(some_entity)
                # auto-commits when the block exits normally
        """
        self._ensure_engine()
        session = self._session_factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def session_no_autocommit(self) -> Session:
        """
        Return a raw session without auto-commit wrapper.

        Caller is responsible for commit/rollback/close.
        Used for FastAPI dependency injection where the framework manages lifecycle.
        """
        self._ensure_engine()
        return self._session_factory()

    def dependency(self):
        """
        Return a FastAPI-compatible dependency that yields a session.

        Usage in routes:
            from packages.core.database import get_storage
            storage = get_storage()

            @router.get("/items")
            def list_items(db: Session = Depends(storage.dependency())):
                return db.query(Item).all()
        """
        provider = self

        def _get_db() -> Generator[Session, None, None]:
            session = provider.session_no_autocommit()
            try:
                yield session
            finally:
                session.close()

        return _get_db

    def init_schema(self, base):
        """
        Create all tables defined in a SQLAlchemy declarative base.

        Args:
            base: The declarative base class (e.g., from core.models import Base).
        """
        engine = self._ensure_engine()
        base.metadata.create_all(engine)

    def dispose(self):
        """Dispose of the engine and all connections. Used in tests and shutdown."""
        if self._engine:
            self._engine.dispose()
            self._engine = None
            self._session_factory = None


# ══════════════════════════════════════════════
# Singleton management
# ══════════════════════════════════════════════

_storage: Optional[StorageProvider] = None


def get_storage() -> StorageProvider:
    """Return the global StorageProvider singleton (lazy-initialized)."""
    global _storage
    if _storage is None:
        _storage = StorageProvider()
    return _storage


def reset_storage():
    """Reset the storage singleton. Used in tests."""
    global _storage
    if _storage:
        _storage.dispose()
    _storage = None
