#!/usr/bin/env python3
"""
STRADA — SQLite → PostgreSQL migration script.

Adaptive: discovers tables and FK order at runtime via SQLAlchemy metadata.
Checks migration level parity before copying any data.

Usage:
    python scripts/sqlite_to_postgres.py [options]

Options:
    --sqlite PATH     Path to SQLite .db file (default: auto-detect)
    --pg URL          PostgreSQL URL (default: STRADA_DB_URL env var)
    --tables T,T,...  Restrict to specific tables (default: all)
    --dry-run         Show row counts, write nothing
    --truncate        Truncate PG tables before inserting
    --batch-size N    Rows per INSERT batch (default: 500)
    --skip-dom        Skip DOM taxonomy tables (dom_nodes etc.) — re-seeded from OWL at startup

Example:
    python scripts/sqlite_to_postgres.py \\
        --sqlite data/strada.db \\
        --pg postgresql://strada:password@localhost:5432/strada \\
        --truncate
"""

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Tables seeded from OWL at startup — no need to migrate
DOM_SEED_TABLES = {"dom_nodes", "dom_sections", "dom_section_items"}

# Migration level table
MIGRATION_TABLE = "alembic_version"   # fallback
STRADA_MIGRATION_TABLE = "app_settings"  # STRADA uses AppSettings for migration tracking


def _detect_sqlite(hint: str | None) -> str:
    if hint:
        return hint
    url = os.environ.get("STRADA_DB_URL", "")
    if url.startswith("sqlite:///"):
        p = url[len("sqlite:///"):]
        return p if os.path.isabs(p) else str(ROOT / p)
    for candidate in [ROOT / "data/strada.db", ROOT / "strada.db", ROOT / "db/strada.db"]:
        if candidate.exists():
            return str(candidate)
    raise FileNotFoundError(
        "Cannot auto-detect SQLite file. Use --sqlite PATH."
    )


def _migration_level(conn, dialect: str) -> int:
    """Return highest applied migration number from STRADA runner."""
    try:
        if dialect == "sqlite":
            cur = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='_strada_migrations'"
            )
            if cur.fetchone():
                cur = conn.execute("SELECT MAX(migration_id) FROM _strada_migrations")
                row = cur.fetchone()
                return int(row[0]) if row and row[0] else 0
        else:
            cur = conn.cursor()
            cur.execute("""
                SELECT to_regclass('_strada_migrations')
            """)
            if cur.fetchone()[0]:
                cur.execute("SELECT MAX(migration_id) FROM _strada_migrations")
                row = cur.fetchone()
                return int(row[0]) if row and row[0] else 0
        return -1  # table doesn't exist
    except Exception:
        return -1


def _migration_level_from_count(conn, dialect: str) -> int:
    """Fallback: count migration files applied by STRADA runner via app_settings."""
    try:
        if dialect == "sqlite":
            cur = conn.execute(
                "SELECT value FROM app_settings WHERE key='db_migration_level' LIMIT 1"
            )
            row = cur.fetchone()
            return int(row[0]) if row else -1
        else:
            cur = conn.cursor()
            cur.execute(
                "SELECT value FROM app_settings WHERE key='db_migration_level' LIMIT 1"
            )
            row = cur.fetchone()
            return int(row[0]) if row else -1
    except Exception:
        return -1


def _get_fk_ordered_tables(sqlite_url: str, pg_url: str, restrict: set | None, skip_dom: bool) -> list[str]:
    """
    Use SQLAlchemy metadata reflection on SQLite to determine FK-safe insertion order.
    Returns tables sorted so dependencies come before dependents.
    """
    from sqlalchemy import create_engine, MetaData, inspect

    engine = create_engine(sqlite_url)
    meta = MetaData()
    meta.reflect(bind=engine)

    all_tables = set(meta.tables.keys())
    if restrict:
        all_tables &= restrict
    if skip_dom:
        all_tables -= DOM_SEED_TABLES

    # Build dependency graph
    deps: dict[str, set] = {t: set() for t in all_tables}
    insp = inspect(engine)
    for table in all_tables:
        try:
            for fk in insp.get_foreign_keys(table):
                referred = fk.get("referred_table")
                if referred and referred in all_tables and referred != table:
                    deps[table].add(referred)
        except Exception as exc:
            print(f"  foreign keys of {table} not readable ({exc}); ordered without them", file=sys.stderr)

    # Topological sort (Kahn's algorithm)
    ordered = []
    no_deps = [t for t, d in deps.items() if not d]
    while no_deps:
        no_deps.sort()
        t = no_deps.pop(0)
        ordered.append(t)
        for other, other_deps in deps.items():
            if t in other_deps:
                other_deps.discard(t)
                if not other_deps and other not in ordered and other not in no_deps:
                    no_deps.append(other)

    # Append any remaining (circular FKs — rare in STRADA)
    remaining = [t for t in sorted(all_tables) if t not in ordered]
    if remaining:
        print(f"  ⚠ Possible circular FKs — appending at end: {remaining}")
    return ordered + remaining


def _migrate_table(sqlite_conn, pg_conn, table: str, batch_size: int,
                   truncate: bool, dry_run: bool) -> dict:
    # Source count
    row = sqlite_conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()
    total = row[0] if row else 0

    if total == 0:
        return {"table": table, "src": 0, "dst": 0, "status": "empty"}

    cur_pg = pg_conn.cursor()

    # Destination count
    try:
        cur_pg.execute(f'SELECT COUNT(*) FROM "{table}"')
        pg_count = cur_pg.fetchone()[0]
    except Exception:
        pg_conn.rollback()
        return {"table": table, "src": total, "dst": 0,
                "status": "SKIP — table not found in PG (run migrations first)"}

    if pg_count > 0 and not truncate:
        return {"table": table, "src": total, "dst": pg_count,
                "status": f"skipped ({pg_count} rows exist — use --truncate to overwrite)"}

    if dry_run:
        return {"table": table, "src": total, "dst": pg_count, "status": "dry-run"}

    if truncate and pg_count > 0:
        try:
            cur_pg.execute(f'TRUNCATE TABLE "{table}" RESTART IDENTITY CASCADE')
            pg_conn.commit()
        except Exception as e:
            pg_conn.rollback()
            return {"table": table, "src": total, "dst": 0, "status": f"TRUNCATE failed: {e}"}

    # Read columns from SQLite
    cur_sq = sqlite_conn.execute(f'SELECT * FROM "{table}" LIMIT 0')
    columns = [d[0] for d in cur_sq.description]
    col_sql = ", ".join(f'"{c}"' for c in columns)
    ph_sql  = ", ".join(["%s"] * len(columns))
    insert  = f'INSERT INTO "{table}" ({col_sql}) VALUES ({ph_sql}) ON CONFLICT DO NOTHING'

    inserted = 0
    cur_sq = sqlite_conn.execute(f'SELECT * FROM "{table}"')
    while True:
        rows = cur_sq.fetchmany(batch_size)
        if not rows:
            break
        try:
            cur_pg.executemany(insert, [tuple(r) for r in rows])
            pg_conn.commit()
            inserted += len(rows)
        except Exception as e:
            pg_conn.rollback()
            return {"table": table, "src": total, "dst": inserted,
                    "status": f"ERROR at row {inserted}: {e}"}

    cur_pg.close()
    return {"table": table, "src": total, "dst": inserted, "status": "ok"}


def main():
    parser = argparse.ArgumentParser(description="STRADA SQLite → PostgreSQL migration")
    parser.add_argument("--sqlite",     default=None)
    parser.add_argument("--pg",         default=None)
    parser.add_argument("--tables",     default=None, help="Comma-separated table names")
    parser.add_argument("--dry-run",    action="store_true")
    parser.add_argument("--truncate",   action="store_true")
    parser.add_argument("--batch-size", type=int, default=500)
    parser.add_argument("--skip-dom",   action="store_true",
                        help="Skip DOM seed tables (dom_nodes, dom_sections, dom_section_items)")
    args = parser.parse_args()

    # ── Connections ───────────────────────────────────────────────────────────
    try:
        sqlite_path = _detect_sqlite(args.sqlite)
    except FileNotFoundError as e:
        print(f"❌  {e}"); sys.exit(1)

    pg_url = args.pg or os.environ.get("STRADA_DB_URL", "")
    if not pg_url or "postgresql" not in pg_url:
        print("❌  No PostgreSQL URL. Set STRADA_DB_URL or use --pg URL")
        sys.exit(1)

    print(f"\nSTRADA SQLite → PostgreSQL")
    print(f"  Source : {sqlite_path}")
    print(f"  Target : {pg_url[:pg_url.rfind('@')+1]}***")
    if args.dry_run:   print("  Mode   : DRY RUN (no writes)")
    if args.truncate:  print("  Mode   : TRUNCATE before insert")
    print()

    # ── Open connections ──────────────────────────────────────────────────────
    import sqlite3
    import psycopg2

    try:
        sq = sqlite3.connect(sqlite_path)
        sq.row_factory = sqlite3.Row
    except Exception as e:
        print(f"❌  Cannot open SQLite: {e}"); sys.exit(1)

    try:
        pg = psycopg2.connect(pg_url)
    except Exception as e:
        print(f"❌  Cannot connect to PostgreSQL: {e}"); sys.exit(1)

    # ── Migration level check ─────────────────────────────────────────────────
    print("Checking migration levels…")
    sq_level = _migration_level_from_count(sq, "sqlite")
    pg_level = _migration_level_from_count(pg, "pg")

    print(f"  SQLite migration level : {sq_level if sq_level >= 0 else 'unknown'}")
    print(f"  PG     migration level : {pg_level if pg_level >= 0 else 'unknown'}")

    if sq_level >= 0 and pg_level >= 0 and sq_level != pg_level:
        print(f"\n⚠  Migration level mismatch: SQLite={sq_level}, PG={pg_level}")
        print("   Run `python run.py` against the PG database first to apply missing migrations.")
        if not args.dry_run:
            ans = input("   Continue anyway? [y/N] ").strip().lower()
            if ans != "y":
                sys.exit(1)
    elif sq_level < 0 or pg_level < 0:
        print("   ⚠  Could not determine migration levels — proceeding with caution.")
    else:
        print(f"  ✅ Both databases at migration level {sq_level}")

    # ── Discover and order tables ─────────────────────────────────────────────
    print("\nDiscovering table order via FK graph…")
    restrict = set(args.tables.split(",")) if args.tables else None
    sqlite_url = f"sqlite:///{sqlite_path}"

    try:
        tables = _get_fk_ordered_tables(sqlite_url, pg_url, restrict, args.skip_dom)
    except Exception as e:
        print(f"❌  Table discovery failed: {e}"); sys.exit(1)

    print(f"  {len(tables)} tables to process\n")

    # ── Migrate ───────────────────────────────────────────────────────────────
    results = []
    t_start = __import__("time").time()

    for table in tables:
        r = _migrate_table(sq, pg, table, args.batch_size, args.truncate, args.dry_run)
        status_icon = "✅" if r["status"] in ("ok", "empty", "dry-run") else (
                      "⏭" if "skipped" in r["status"] else "❌")
        print(f"  {status_icon} {table:<45} {r['src']:>7} rows  →  {r['status']}")
        results.append(r)

    elapsed = __import__("time").time() - t_start

    # ── Summary ───────────────────────────────────────────────────────────────
    ok      = [r for r in results if r["status"] == "ok"]
    empty   = [r for r in results if r["status"] == "empty"]
    skipped = [r for r in results if "skipped" in r["status"]]
    errors  = [r for r in results if "ERROR" in r["status"] or "failed" in r["status"] or "SKIP" in r["status"]]

    total_rows = sum(r["dst"] for r in ok)

    print(f"""
Summary
  ✅ Migrated : {len(ok)} tables, {total_rows:,} rows
  ⏭  Skipped  : {len(skipped)} tables (already populated)
  ○  Empty    : {len(empty)} tables
  ❌ Errors   : {len(errors)} tables
  ⏱  Time     : {elapsed:.1f}s
""")

    if errors:
        print("Error details:")
        for r in errors:
            print(f"  {r['table']}: {r['status']}")
        sys.exit(1)

    sq.close()
    pg.close()


if __name__ == "__main__":
    main()
