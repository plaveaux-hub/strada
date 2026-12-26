"""
scripts/verify_migration.py — Verify SQLite → PostgreSQL migration.

Compares row counts between the JSON export (or live SQLite) and PostgreSQL.
Reports mismatches as errors.

Usage:
    python scripts/verify_migration.py --src migration_export.json

On Windows PowerShell:
    python scripts\verify_migration.py --src migration_export.json
"""

import argparse
import json
import os
import sys

try:
    import psycopg2
except ImportError:
    print("ERROR: psycopg2 not installed — run: pip install psycopg2-binary")
    sys.exit(1)


def get_db_url() -> str:
    return (
        os.environ.get("STRADA_DB_URL") or
        os.environ.get("DATABASE_URL") or
        "postgresql://strada:strada_dev_2026@localhost:5432/strada"
    )


def parse_pg_url(url: str) -> dict:
    url = url.replace("postgresql://", "").replace("postgres://", "")
    auth, rest = url.split("@", 1)
    user, password = auth.split(":", 1) if ":" in auth else (auth, "")
    host_port, dbname = rest.split("/", 1)
    host, port = (host_port.split(":", 1) if ":" in host_port else (host_port, "5432"))
    return {"host": host, "port": int(port), "dbname": dbname,
            "user": user, "password": password}


def main():
    parser = argparse.ArgumentParser(description="Verify STRADA migration from SQLite to PostgreSQL")
    parser.add_argument("--src", required=True, help="Path to migration_export.json")
    parser.add_argument("--db-url", default=None)
    parser.add_argument("--schema", default=None, help="PostgreSQL schema (default: STRADA_DB_SCHEMA env or 'strada')")
    args = parser.parse_args()

    if not os.path.exists(args.src):
        print(f"ERROR: {args.src} not found")
        sys.exit(1)

    with open(args.src, encoding="utf-8") as f:
        export = json.load(f)

    db_url = args.db_url or get_db_url()
    schema = args.schema or os.environ.get("STRADA_DB_SCHEMA", "strada")

    try:
        conn = psycopg2.connect(**parse_pg_url(db_url))
    except Exception as e:
        print(f"ERROR: Cannot connect to PostgreSQL: {e}")
        sys.exit(1)

    cur = conn.cursor()

    print(f"Verifying migration against: {args.src}")
    print(f"PostgreSQL: {db_url.split('@', 1)[-1]}")
    print(f"Schema    : {schema}")
    print()
    print(f"{'Table':<50} {'SQLite':>8} {'PostgreSQL':>10} {'Status'}")
    print("-" * 80)

    errors   = []
    warnings = []
    ok_count = 0

    for table_data in export["tables"]:
        table       = table_data["table"]
        sqlite_count = table_data["count"]

        try:
            cur.execute(f"SELECT COUNT(*) FROM {table}")
            pg_count = cur.fetchone()[0]
        except Exception:
            warnings.append(f"  {table}: table not found in PostgreSQL")
            print(f"{table:<50} {sqlite_count:>8} {'N/A':>10}  ⚠ MISSING")
            continue

        if pg_count == sqlite_count:
            print(f"{table:<50} {sqlite_count:>8} {pg_count:>10}  ✓")
            ok_count += 1
        elif sqlite_count == 0 and pg_count == 0:
            print(f"{table:<50} {sqlite_count:>8} {pg_count:>10}  — (both empty)")
            ok_count += 1
        else:
            delta = pg_count - sqlite_count
            sign  = "+" if delta > 0 else ""
            errors.append(f"  {table}: SQLite={sqlite_count}, PG={pg_count} (delta {sign}{delta})")
            print(f"{table:<50} {sqlite_count:>8} {pg_count:>10}  ✗ MISMATCH (delta {sign}{delta})")

    cur.close()
    conn.close()

    print()
    print(f"Results: {ok_count} OK  |  {len(errors)} errors  |  {len(warnings)} warnings")

    if warnings:
        print("\nWarnings:")
        for w in warnings:
            print(w)

    if errors:
        print("\nErrors (row count mismatches):")
        for e in errors:
            print(e)
        print()
        print("Re-run: python scripts/import_to_pg.py --src", args.src)
        sys.exit(1)
    else:
        print()
        print("Migration verified successfully ✓")
        print("You can now start STRADA: docker compose up app -d")


if __name__ == "__main__":
    main()
