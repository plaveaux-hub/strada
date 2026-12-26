"""
STRADA Migration Runner

A lightweight migration system that:
- Runs numbered migration scripts in order
- Tracks which migrations have already run (in _migration_history table)
- Each migration is idempotent (safe to re-run)
- Prints clear status messages

Usage:
    from migrations.runner import run_all_migrations
    run_all_migrations(engine)

Or standalone:
    python -m migrations.runner
"""

import importlib
import os
import logging
from datetime import datetime
from sqlalchemy import text
from sqlalchemy.engine import Engine

logger = logging.getLogger("strada.migrations")

MIGRATIONS_DIR = os.path.dirname(os.path.abspath(__file__))


def _real_engine(engine) -> Engine:
    """Return the SQLAlchemy Engine behind ``engine``.

    ``core.database.engine`` is a lazy proxy. An ORM ``Session`` bound to the proxy resolves some
    operations through the proxy and others through the real engine (``bind.engine``), so one
    session can hold two SQLite connections and lock itself out ("database is locked" on the first
    write after a commit, seen in m106). Migrations therefore always receive the real engine.
    """
    if isinstance(engine, Engine):
        return engine
    real = getattr(engine, "engine", None)
    if isinstance(real, Engine):
        return real
    from packages.core.database.provider import get_storage
    return get_storage().get_engine()


def _ensure_history_table(engine: Engine):
    """Create _migration_history table if it doesn't exist."""
    with engine.connect() as conn:
        is_pg = engine.dialect.name == "postgresql"
        pk = "SERIAL PRIMARY KEY" if is_pg else "INTEGER PRIMARY KEY AUTOINCREMENT"
        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS _migration_history (
                id {pk},
                name VARCHAR(200) NOT NULL UNIQUE,
                applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """))
        conn.commit()


def _already_applied(engine: Engine, name: str) -> bool:
    """Check if a migration has already been applied."""
    with engine.connect() as conn:
        result = conn.execute(
            text("SELECT 1 FROM _migration_history WHERE name = :name"),
            {"name": name}
        )
        return result.fetchone() is not None


def _mark_applied(engine: Engine, name: str):
    """Record that a migration has been applied."""
    with engine.connect() as conn:
        conn.execute(
            text("INSERT INTO _migration_history (name, applied_at) VALUES (:name, :ts)"),
            {"name": name, "ts": datetime.utcnow().isoformat()}
        )
        conn.commit()


def _discover_migrations():
    """Find all migration scripts in this directory, sorted by number."""
    scripts = []
    for filename in sorted(os.listdir(MIGRATIONS_DIR)):
        if filename.startswith("m") and filename.endswith(".py") and "_" in filename:
            # Expected format: m001_description.py
            module_name = filename[:-3]  # strip .py
            scripts.append((filename, module_name))
    return scripts


def run_all_migrations(engine: Engine) -> dict:
    """
    Run all pending migrations in order.

    Returns: { "applied": [...], "skipped": [...], "failed": [...] }
    """
    engine = _real_engine(engine)
    _ensure_history_table(engine)

    migrations = _discover_migrations()
    applied = []
    skipped = []
    failed = []

    for filename, module_name in migrations:
        if _already_applied(engine, module_name):
            skipped.append(module_name)
            continue

        try:
            # Import the migration module
            mod = importlib.import_module(f"migrations.{module_name}")

            # Each migration must have a run(engine) function
            if not hasattr(mod, "run"):
                logger.warning(f"Migration {filename} has no run() function — skipping")
                continue

            logger.info(f"Running migration: {module_name}")
            result = mod.run(engine)
            _mark_applied(engine, module_name)
            applied.append(module_name)

            detail = f" — {result}" if result else ""
            print(f"[STRADA] ✅ Migration {module_name}{detail}")

        except Exception as e:
            failed.append((module_name, str(e)))
            print(f"[STRADA] ⚠️ Migration {module_name} failed: {e}")
            # Continue with next migration — don't halt everything

    summary = {
        "applied": applied,
        "skipped": skipped,
        "failed": failed,
    }

    total = len(applied) + len(skipped) + len(failed)
    print(f"[STRADA] Migrations: {len(applied)} applied, {len(skipped)} already done, "
          f"{len(failed)} failed (total: {total})")

    return summary


if __name__ == "__main__":
    import sys
    sys.path.insert(0, os.path.join(MIGRATIONS_DIR, ".."))
    from core.database import engine
    run_all_migrations(engine)
