"""
scripts/export_sqlite.py — Export STRADA SQLite database to JSON.

Run this BEFORE switching to PostgreSQL, while STRADA still runs on SQLite.

Usage (from the STRADA root folder):
    python scripts/export_sqlite.py --out migration_export.json

On Windows PowerShell:
    python scripts\\export_sqlite.py --out migration_export.json

The output file contains all table data in insertion order,
suitable for import_to_pg.py.
"""

import argparse
import json
import os
import sqlite3
import sys
from datetime import datetime


# Tables to skip (internal SQLite system tables and migration tracking)
SKIP_TABLES = {
    "sqlite_sequence",
    "sqlite_stat1",
    "sqlite_stat2",
    "sqlite_stat3",
    "sqlite_stat4",
}


def find_db(db_path: str | None) -> str:
    """Locate the SQLite database file."""
    candidates = [
        db_path,
        "db/strada.db",
        "strada.db",
        os.path.join(os.path.dirname(__file__), "..", "db", "strada.db"),
    ]
    for path in candidates:
        if path and os.path.exists(path):
            return os.path.abspath(path)
    print("ERROR: Could not find strada.db")
    print("Tried:", [c for c in candidates if c])
    print("\nRun from the STRADA root folder, or pass --db path/to/strada.db")
    sys.exit(1)


def get_table_order(conn: sqlite3.Connection) -> list[str]:
    """
    Return tables in topological order (parents before children)
    to respect foreign key constraints on import.
    """
    cur = conn.cursor()
    cur.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
    all_tables = [row[0] for row in cur.fetchall() if row[0] not in SKIP_TABLES]

    # Build FK dependency graph
    deps: dict[str, set[str]] = {t: set() for t in all_tables}
    for table in all_tables:
        cur.execute(f"PRAGMA foreign_key_list({table})")
        for fk in cur.fetchall():
            ref_table = fk[2]
            if ref_table in deps and ref_table != table:
                deps[table].add(ref_table)

    # Kahn's topological sort
    in_degree = {t: 0 for t in all_tables}
    for table, parents in deps.items():
        for parent in parents:
            in_degree[table] = in_degree.get(table, 0) + 1

    # Start with tables that have no dependencies
    queue = [t for t in all_tables if in_degree[t] == 0]
    ordered = []
    while queue:
        t = queue.pop(0)
        ordered.append(t)
        for other in all_tables:
            if t in deps.get(other, set()):
                in_degree[other] -= 1
                if in_degree[other] == 0:
                    queue.append(other)

    # Any tables not yet ordered (circular FK or isolated) go at the end
    remaining = [t for t in all_tables if t not in ordered]
    return ordered + remaining


def export_table(conn: sqlite3.Connection, table: str) -> dict:
    """Export a single table as {columns, rows}."""
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()

    cur.execute(f"SELECT * FROM {table}")
    rows = cur.fetchall()

    if not rows:
        # Get column names even for empty tables
        cur.execute(f"PRAGMA table_info({table})")
        columns = [row[1] for row in cur.fetchall()]
        return {"table": table, "columns": columns, "rows": [], "count": 0}

    columns = list(rows[0].keys())
    data = []
    for row in rows:
        record = {}
        for col in columns:
            val = row[col]
            # SQLite stores booleans as 0/1 — keep as-is
            record[col] = val
        data.append(record)

    return {"table": table, "columns": columns, "rows": data, "count": len(data)}


def main():
    parser = argparse.ArgumentParser(description="Export STRADA SQLite DB to JSON")
    parser.add_argument("--db",  default=None, help="Path to strada.db (auto-detected if omitted)")
    parser.add_argument("--out", required=True, help="Output JSON file path")
    parser.add_argument("--tables", default=None, help="Comma-separated list of tables (default: all)")
    args = parser.parse_args()

    db_path = find_db(args.db)
    print(f"Source database : {db_path}")
    print(f"Output file     : {args.out}")
    print()

    conn = sqlite3.connect(db_path)
    conn.row_factory = None  # reset for PRAGMA calls

    # Get ordered table list
    if args.tables:
        tables = [t.strip() for t in args.tables.split(",")]
    else:
        tables = get_table_order(conn)

    print(f"Tables to export: {len(tables)}")

    export = {
        "meta": {
            "exported_at":   datetime.utcnow().isoformat() + "Z",
            "source_db":     db_path,
            "strada_version": "v0.72",
            "table_count":   len(tables),
        },
        "tables": [],
    }

    total_rows = 0
    for table in tables:
        try:
            data = export_table(conn, table)
            export["tables"].append(data)
            total_rows += data["count"]
            print(f"  {table:50s} {data['count']:6d} rows")
        except Exception as e:
            print(f"  WARNING: Could not export {table}: {e}")

    conn.close()

    print()
    print(f"Total rows exported: {total_rows:,}")

    # Write JSON
    out_path = args.out
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(export, f, ensure_ascii=False, indent=2, default=str)

    size_mb = os.path.getsize(out_path) / (1024 * 1024)
    print(f"Export written  : {out_path} ({size_mb:.1f} MB)")
    print()
    print("Next step: python scripts/import_to_pg.py --src", out_path)


if __name__ == "__main__":
    main()
