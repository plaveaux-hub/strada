"""
repair_db.py
============
Repairs a corrupted SQLite database via PRAGMA integrity_check + dump/restore.

Usage
-----
  python scripts/repair_db.py              # repairs the default DB
  python scripts/repair_db.py --db path/to/strada.db
  python scripts/repair_db.py --check-only # diagnostic sans modification
"""

import argparse
import os
import shutil
import sqlite3
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def find_db_path() -> str:
    """Locate the STRADA database from core/database.py config."""
    try:
        from core.database import engine
        url = str(engine.url)
        # sqlite:///./strada.db  or  sqlite:////absolute/path
        if url.startswith("sqlite:///"):
            path = url[len("sqlite:///"):]
            if not os.path.isabs(path):
                path = os.path.join(ROOT, path)
            return os.path.normpath(path)
    except Exception as exc:
        print(f"Could not read the database URL from the settings ({exc}); using the default path.", file=sys.stderr)
    # Fallback: search common locations
    for name in ["strada.db", "app.db", "database.db"]:
        candidate = os.path.join(ROOT, name)
        if os.path.exists(candidate):
            return candidate
    raise FileNotFoundError(
        "Cannot locate STRADA database. Use --db to specify the path."
    )


def integrity_check(db_path: str) -> list[str]:
    """Run PRAGMA integrity_check and return list of errors (empty = OK)."""
    try:
        con = sqlite3.connect(db_path)
        try:
            rows = con.execute("PRAGMA integrity_check").fetchall()
            if rows and rows[0][0] == "ok":
                return []
            return [r[0] for r in rows]
        finally:
            con.close()
    except sqlite3.DatabaseError as e:
        return [f"PRAGMA failed ({e}) — database too corrupt for standard check"]


def repair_db(db_path: str, dry_run: bool = False) -> bool:
    """
    Repair a corrupted SQLite database using the dump/restore technique.
    Creates a backup before modifying anything.
    Returns True if repair succeeded.
    """
    print(f"\nDatabase : {db_path}")
    print(f"Size     : {os.path.getsize(db_path) / 1024:.1f} KB")

    # Step 1: integrity check
    print("\n[1/4] Running integrity check...")
    errors = integrity_check(db_path)
    if not errors:
        print("  ✓ Database is healthy — no repair needed.")
        return True

    print(f"  ✗ {len(errors)} integrity error(s) found:")
    for e in errors[:10]:
        print(f"    - {e}")
    if len(errors) > 10:
        print(f"    ... and {len(errors) - 10} more")

    if dry_run:
        print("\nDRY RUN — repair not executed.")
        return False

    # Step 2: backup
    ts = time.strftime("%Y%m%d_%H%M%S")
    backup_path = db_path + f".backup_{ts}"
    print(f"\n[2/4] Creating backup → {backup_path}")
    shutil.copy2(db_path, backup_path)
    print(f"  ✓ Backup created ({os.path.getsize(backup_path) / 1024:.1f} KB)")

    # Step 3: dump all recoverable SQL
    print("\n[3/4] Dumping recoverable data...")
    recovered_path = db_path + ".recovered.sql"
    rows_dumped = 0
    try:
        source = sqlite3.connect(db_path)
        with open(recovered_path, "w", encoding="utf-8") as f:
            for line in source.iterdump():
                f.write(line + "\n")
                if line.startswith("INSERT"):
                    rows_dumped += 1
        source.close()
        print(f"  ✓ {rows_dumped} INSERT rows recovered")
    except Exception as e:
        print(f"  ✗ Dump failed: {e}")
        print("  Database may be too corrupted for automatic repair.")
        print(f"  Backup preserved at: {backup_path}")
        return False

    # Step 4: restore into new file
    print("\n[4/4] Restoring into new database...")
    new_db_path = db_path + ".new"
    try:
        dest = sqlite3.connect(new_db_path)
        with open(recovered_path, "r", encoding="utf-8") as f:
            sql = f.read()
        dest.executescript(sql)
        dest.execute("PRAGMA integrity_check")
        dest.close()

        # Verify the new DB
        new_errors = integrity_check(new_db_path)
        if new_errors:
            print(f"  ✗ Restored DB still has {len(new_errors)} error(s)")
            return False

        # Replace original
        os.replace(new_db_path, db_path)
        os.remove(recovered_path)

        # Remove WAL/SHM leftovers
        for ext in ["-wal", "-shm"]:
            stale = db_path + ext
            if os.path.exists(stale):
                os.remove(stale)
                print(f"  Removed stale file: {stale}")

        print(f"  ✓ Database repaired successfully")
        print(f"  Backup kept at: {backup_path}")
        return True

    except Exception as e:
        print(f"  ✗ Restore failed: {e}")
        if os.path.exists(new_db_path):
            os.remove(new_db_path)
        print(f"  Original backup preserved at: {backup_path}")
        return False


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Repair a corrupted STRADA SQLite database."
    )
    parser.add_argument("--db", default=None, help="Path to .db file")
    parser.add_argument(
        "--check-only", action="store_true",
        help="Run integrity check only, no repair"
    )
    args = parser.parse_args()

    db_path = args.db or find_db_path()

    if not os.path.exists(db_path):
        print(f"ERROR: File not found: {db_path}")
        sys.exit(1)

    if args.check_only:
        errors = integrity_check(db_path)
        if not errors:
            print(f"✓ {db_path} — OK")
        else:
            print(f"✗ {db_path} — {len(errors)} error(s):")
            for e in errors:
                print(f"  {e}")
        sys.exit(0 if not errors else 1)

    ok = repair_db(db_path, dry_run=False)
    sys.exit(0 if ok else 1)
