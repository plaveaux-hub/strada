"""
scripts/import_to_pg.py — Import STRADA SQLite export into PostgreSQL.

Run AFTER:
  1. docker compose up db -d        (PostgreSQL running)
  2. python migrate.py               (tables created on PG)
  3. python scripts/export_sqlite.py (data exported from SQLite)

Usage:
    python scripts/import_to_pg.py --src migration_export.json

On Windows PowerShell:
    python scripts\\import_to_pg.py --src migration_export.json

The script:
  - Disables FK checks during import (re-enables at the end)
  - Truncates each table before inserting (clean slate)
  - Resets PostgreSQL sequences after insert so auto-increment works correctly
  - Reports row counts per table
"""

import argparse
import json
import os
import sys

try:
    import psycopg2
    import psycopg2.extras
except ImportError:
    print("ERROR: psycopg2 not installed.")
    print("Run: pip install psycopg2-binary")
    sys.exit(1)


def get_db_url() -> str:
    """Get PostgreSQL connection URL from environment."""
    url = (
        os.environ.get("STRADA_DB_URL") or
        os.environ.get("DATABASE_URL") or
        "postgresql://strada:strada_dev_2026@localhost:5432/strada"
    )
    return url


def parse_pg_url(url: str) -> dict:
    """Parse postgresql://user:pass@host:port/dbname into psycopg2 kwargs."""
    # Strip scheme
    url = url.replace("postgresql://", "").replace("postgres://", "")
    # user:pass@host:port/dbname
    auth, rest = url.split("@", 1)
    user, password = auth.split(":", 1) if ":" in auth else (auth, "")
    host_port, dbname = rest.split("/", 1)
    if ":" in host_port:
        host, port = host_port.split(":", 1)
        port = int(port)
    else:
        host, port = host_port, 5432

    return {
        "host":     host,
        "port":     port,
        "dbname":   dbname,
        "user":     user,
        "password": password,
    }


def get_pg_tables(cur, schema: str = "strada") -> set[str]:
    """Return set of existing table names in the given schema."""
    cur.execute("""
        SELECT tablename FROM pg_tables
        WHERE schemaname = %s
    """, (schema,))
    return {row[0] for row in cur.fetchall()}


def reset_sequence(cur, table: str, pk_col: str = "id") -> None:
    """Reset the PostgreSQL sequence for a table's primary key after bulk insert."""
    try:
        cur.execute(f"""
            SELECT setval(
                pg_get_serial_sequence('{table}', '{pk_col}'),
                COALESCE((SELECT MAX({pk_col}) FROM {table}), 0) + 1,
                false
            )
        """)
    except Exception:
        pass  # Table may not have a serial PK — skip silently


_current_schema = "strada"  # set by main() before import loop


def import_table(cur, table_data: dict, pg_tables: set[str]) -> int:
    """Import one table. Returns number of rows inserted."""
    table   = table_data["table"]
    columns = table_data["columns"]
    rows    = table_data["rows"]

    if table not in pg_tables:
        print(f"  SKIP  {table:50s} (table not in PG — run migrate.py first)")
        return 0

    if not rows:
        print(f"  EMPTY {table:50s}")
        return 0

    # Savepoint name (safe chars only)
    sp = "sp_" + table.replace(".", "_").replace("-", "_")

    # Use savepoint so one table failure doesn't abort the whole transaction
    cur.execute(f"SAVEPOINT {sp}")
    try:
        # Plain TRUNCATE — no RESTART IDENTITY (doesn't work on varchar PKs like dom_nodes)
        cur.execute(f"TRUNCATE TABLE {table} CASCADE")

        # Get PG column info: names and types
        cur.execute("""
            SELECT column_name, data_type FROM information_schema.columns
            WHERE table_schema = %s AND table_name = %s
        """, (_current_schema, table,))
        pg_col_info = {row[0]: row[1] for row in cur.fetchall()}
        pg_col_names = set(pg_col_info.keys())
        bool_cols = {c for c, t in pg_col_info.items() if t == 'boolean'}

        # Only insert columns that exist in PG (handles renamed/dropped SQLite columns)
        valid_columns = [c for c in columns if c in pg_col_names]
        if not valid_columns:
            print(f"  SKIP  {table:50s} (no matching columns)")
            cur.execute(f"RELEASE SAVEPOINT {sp}")
            return 0

        def _cast_row(row):
            return tuple(
                bool(row[c]) if (c in bool_cols and row[c] is not None) else row[c]
                for c in valid_columns
            )

        # Batch insert — only valid columns
        placeholders = ", ".join(["%s"] * len(valid_columns))
        col_list     = ", ".join(valid_columns)
        sql          = f"INSERT INTO {table} ({col_list}) VALUES ({placeholders})"

        batch = [_cast_row(row) for row in rows]
        psycopg2.extras.execute_batch(cur, sql, batch, page_size=500)

        # Reset sequences for integer PKs
        if "id" in valid_columns and pg_col_info.get("id") in ("integer", "bigint"):
            reset_sequence(cur, table, "id")

        cur.execute(f"RELEASE SAVEPOINT {sp}")
        return len(rows)

    except Exception as e:
        cur.execute(f"ROLLBACK TO SAVEPOINT {sp}")
        print(f"  ERROR {table:50s} {e}")
        return 0


def main():
    parser = argparse.ArgumentParser(description="Import STRADA SQLite export into PostgreSQL")
    parser.add_argument("--src", required=True, help="Path to migration_export.json")
    parser.add_argument("--db-url", default=None, help="PostgreSQL URL (default: STRADA_DB_URL env)")
    parser.add_argument("--schema", default=None, help="PostgreSQL schema (default: STRADA_DB_SCHEMA env or 'strada')")
    parser.add_argument("--dry-run", action="store_true", help="Preview only, no actual import")
    args = parser.parse_args()

    if not os.path.exists(args.src):
        print(f"ERROR: Source file not found: {args.src}")
        sys.exit(1)

    db_url = args.db_url or get_db_url()
    schema = args.schema or os.environ.get("STRADA_DB_SCHEMA", "strada")
    print(f"Source file     : {args.src}")
    print(f"Schema          : {schema}")
    print(f"Target database : {db_url.split('@', 1)[-1] if '@' in db_url else db_url}")
    print(f"Dry run         : {args.dry_run}")
    print()

    # Load export
    with open(args.src, encoding="utf-8") as f:
        export = json.load(f)

    meta   = export["meta"]
    tables = export["tables"]

    print(f"Export from     : {meta['exported_at']}")
    print(f"Tables          : {meta['table_count']}")
    print()

    if args.dry_run:
        print("DRY RUN — no changes will be made")
        for t in tables:
            print(f"  Would import: {t['table']:50s} {t['count']:6d} rows")
        return

    # Connect to PostgreSQL
    try:
        pg_params = parse_pg_url(db_url)
        conn = psycopg2.connect(**pg_params)
    except Exception as e:
        print(f"ERROR: Could not connect to PostgreSQL: {e}")
        print(f"Make sure PostgreSQL is running: docker compose up db -d")
        sys.exit(1)

    print("Connected to PostgreSQL ✓")
    print()

    conn.autocommit = False
    cur = conn.cursor()

    try:
        # Get existing PG tables
        pg_tables = get_pg_tables(cur, schema)
        print(f"Tables in PostgreSQL: {len(pg_tables)}")
        print()

        # Disable FK constraints temporarily for safe bulk import
        cur.execute("SET session_replication_role = 'replica'")

        total_rows = 0
        skipped    = 0

        for table_data in tables:
            inserted = import_table(cur, table_data, pg_tables)
            if inserted > 0:
                total_rows += inserted
                print(f"  OK    {table_data['table']:50s} {inserted:6d} rows")
            else:
                skipped += 1

        # Re-enable FK constraints
        cur.execute("SET session_replication_role = 'origin'")

        conn.commit()
        print()
        print(f"Import complete ✓")
        print(f"  Rows imported : {total_rows:,}")
        print(f"  Tables skipped: {skipped}")
        print()
        print("Next step: python scripts/verify_migration.py")

    except Exception as e:
        conn.rollback()
        print(f"\nERROR during import: {e}")
        print("Transaction rolled back — PostgreSQL unchanged.")
        raise
    finally:
        cur.close()
        conn.close()


if __name__ == "__main__":
    main()
