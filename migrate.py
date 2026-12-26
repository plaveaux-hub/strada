"""
migrate.py — STRADA database migration script.

Run this once after setting up PostgreSQL to create all tables
and apply all migrations.

Usage (from the STRADA root folder):

    python migrate.py

On Windows PowerShell:

    python migrate.py

Prerequisites:
    - PostgreSQL running (docker compose up db -d)
    - STRADA_DB_URL set in .env or environment
    - pip install -r requirements.txt done

What it does:
    1. Reads STRADA_DB_URL from environment (or .env file)
    2. Creates all SQLAlchemy model tables (CREATE TABLE IF NOT EXISTS)
    3. Runs all numbered migrations in order (m001 → the latest)
    4. Skips migrations already applied (idempotent)
    5. Reports status for each migration
"""

import os
import sys
import time

# ── Load .env if present ──────────────────────────────────────────────────────
def _load_dotenv():
    env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if not os.path.exists(env_path):
        return
    with open(env_path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value

_load_dotenv()

# ── Ensure project root is on sys.path ────────────────────────────────────────
project_dir = os.path.dirname(os.path.abspath(__file__))
if project_dir not in sys.path:
    sys.path.insert(0, project_dir)

# ── Main ──────────────────────────────────────────────────────────────────────
def main():
    from packages.core.config.settings import get_config, reset_config
    reset_config()
    cfg = get_config()

    print("=" * 60)
    print("  STRADA — Database Migration")
    print("=" * 60)
    print(f"  Database : {cfg.db_url}")
    print()

    # Confirm PostgreSQL if expected
    if "postgresql" in cfg.db_url:
        print("  Backend  : PostgreSQL")
        _wait_for_postgres(cfg.db_url)
    else:
        print("  Backend  : SQLite")

    print()

    # 1. Create all tables
    print("Step 1 — Creating tables from SQLAlchemy models...")
    from core.database import init_database
    init_database()
    print("         Done ✓")
    print()

    # 2. Run migrations
    print("Step 2 — Running migrations...")
    from packages.core.database.provider import get_storage
    from migrations.runner import run_all_migrations
    # Use the real SQLAlchemy engine (not the proxy wrapper)
    # Schema is set via search_path in the provider's connect event
    real_engine = get_storage().get_engine()
    print(f"  Schema   : {cfg.db_schema}")
    run_all_migrations(real_engine)
    print()
    print("=" * 60)
    print("  Migration complete ✓")
    print("=" * 60)
    print()

    if "postgresql" in cfg.db_url:
        print("Next step:")
        print("  python scripts\\\\import_to_pg.py --src migration_export.json")
    else:
        print("Database is ready. Start STRADA with:")
        print("  python run.py")


def _wait_for_postgres(db_url: str, timeout: int = 30):
    """Wait until PostgreSQL accepts connections."""
    try:
        import psycopg2
    except ImportError:
        print("  WARNING: psycopg2 not installed — cannot verify PostgreSQL connection")
        print("  Run: pip install psycopg2-binary")
        return

    # Parse URL
    url = db_url.replace("postgresql://", "").replace("postgres://", "")
    auth, rest = url.split("@", 1)
    user, password = auth.split(":", 1) if ":" in auth else (auth, "")
    host_port, dbname = rest.split("/", 1)
    host, port = (host_port.split(":", 1) if ":" in host_port else (host_port, "5432"))

    print(f"  Waiting for PostgreSQL at {host}:{port}...", end="", flush=True)
    deadline = time.time() + timeout
    last_err = None
    while time.time() < deadline:
        try:
            conn = psycopg2.connect(
                host=host, port=int(port), dbname=dbname,
                user=user, password=password,
                connect_timeout=2,
            )
            conn.close()
            print(" ready ✓")
            return
        except Exception as e:
            last_err = e
            print(".", end="", flush=True)
            time.sleep(1)

    print()
    print(f"\nERROR: PostgreSQL not reachable after {timeout}s: {last_err}")
    print("Make sure Docker is running: docker compose up db -d")
    sys.exit(1)


if __name__ == "__main__":
    main()
