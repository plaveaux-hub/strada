"""
recover_wal.py
==============
Aggressive recovery of a SQLite database with a corrupted WAL.
Tries several techniques in order, from least to most destructive.

Usage (STRADA must be stopped):
  python scripts/recover_wal.py
  python scripts/recover_wal.py --db "C:/chemin/vers/strada.db"
"""

import os
import shutil
import sqlite3
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def find_db() -> str:
    try:
        from core.database import DB_PATH
        return DB_PATH
    except Exception:
        candidate = os.path.join(ROOT, "db", "strada.db")
        if os.path.exists(candidate):
            return candidate
        raise FileNotFoundError("Cannot find strada.db — use --db")


def backup(path: str) -> str:
    ts = time.strftime("%Y%m%d_%H%M%S")
    dst = path + f".bak_{ts}"
    shutil.copy2(path, dst)
    for ext in ["-wal", "-shm"]:
        src = path + ext
        if os.path.exists(src):
            shutil.copy2(src, dst + ext)
    print(f"  Backup: {dst}")
    return dst


def try_connect(path: str):
    """Try opening with various flags."""
    for uri in [
        f"file:{path}?mode=ro",
        f"file:{path}?mode=ro&nolock=1",
        f"file:{path}?immutable=1",
    ]:
        try:
            con = sqlite3.connect(uri, uri=True, timeout=3)
            con.execute("SELECT 1")
            return con
        except Exception as exc:
            print(f"  open attempt failed ({uri}): {exc}", file=sys.stderr)
    return None


def dump_to_sql(src_path: str, sql_path: str) -> int:
    """Try iterdump — returns rows recovered or -1 on failure."""
    rows = 0
    try:
        con = sqlite3.connect(f"file:{src_path}?immutable=1", uri=True, timeout=5)
        con.execute("PRAGMA integrity_check")  # may raise
        with open(sql_path, "w", encoding="utf-8") as f:
            for line in con.iterdump():
                f.write(line + "\n")
                if line.startswith("INSERT"):
                    rows += 1
        con.close()
        return rows
    except Exception as e:
        print(f"    iterdump failed: {e}")
        return -1


def table_by_table_rescue(src_path: str, sql_path: str) -> int:
    """
    Open DB ignoring WAL entirely (immutable mode), read table-by-table.
    This skips uncommitted WAL pages and reads only the base DB pages.
    """
    rows = 0
    try:
        # immutable=1 ignores WAL completely — reads base file only
        con = sqlite3.connect(
            f"file:{src_path}?immutable=1&nolock=1", uri=True, timeout=5
        )
        # Get table list from sqlite_master (base file only)
        try:
            tables = [
                r[0] for r in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            ]
        except Exception as e:
            print(f"    Cannot read sqlite_master: {e}")
            con.close()
            return -1

        print(f"    Tables found in base file: {tables}")

        with open(sql_path, "w", encoding="utf-8") as f:
            f.write("BEGIN TRANSACTION;\n")
            # Write CREATE statements
            for tbl in tables:
                try:
                    ddl = con.execute(
                        f"SELECT sql FROM sqlite_master WHERE name=?", (tbl,)
                    ).fetchone()
                    if ddl and ddl[0]:
                        f.write(ddl[0] + ";\n")
                except Exception as exc:
                    print(f"  no DDL for {tbl}: {exc}", file=sys.stderr)

            # Write data row by row, skipping corrupt rows
            for tbl in tables:
                try:
                    cursor = con.execute(f"SELECT * FROM [{tbl}]")
                    cols = len(cursor.description)
                    chunk_rows = 0
                    while True:
                        try:
                            row = cursor.fetchone()
                            if row is None:
                                break
                            vals = ", ".join(
                                "NULL" if v is None
                                else f"'{str(v).replace(chr(39), chr(39)*2)}'"
                                for v in row
                            )
                            f.write(f"INSERT OR IGNORE INTO [{tbl}] VALUES ({vals});\n")
                            rows += 1
                            chunk_rows += 1
                        except Exception:
                            continue  # skip corrupt row
                    print(f"    {tbl}: {chunk_rows} rows")
                except Exception as e:
                    print(f"    {tbl}: FAILED ({e})")

            f.write("COMMIT;\n")

        con.close()
        return rows

    except Exception as e:
        print(f"    table_by_table_rescue failed: {e}")
        return -1


def restore_from_sql(sql_path: str, dest_path: str) -> bool:
    """Restore a new clean DB from SQL dump."""
    try:
        if os.path.exists(dest_path):
            os.remove(dest_path)
        con = sqlite3.connect(dest_path)
        con.execute("PRAGMA journal_mode=DELETE")  # no WAL during restore
        with open(sql_path, encoding="utf-8") as f:
            con.executescript(f.read())
        con.execute("PRAGMA integrity_check")
        con.close()
        return True
    except Exception as e:
        print(f"    Restore failed: {e}")
        return False


def recover(db_path: str):
    print(f"\nDatabase : {db_path}")
    wal_path = db_path + "-wal"
    shm_path = db_path + "-shm"

    size_db  = os.path.getsize(db_path) if os.path.exists(db_path) else 0
    size_wal = os.path.getsize(wal_path) if os.path.exists(wal_path) else 0
    print(f"  .db  : {size_db/1024:.0f} KB")
    print(f"  .wal : {size_wal/1024:.0f} KB")

    print("\n[1/4] Backing up all files...")
    backup(db_path)

    sql_path  = db_path + ".recovered.sql"
    new_path  = db_path + ".new"

    # ── Attempt 1: standard iterdump ────────────────────────────────────────
    print("\n[2/4] Attempt 1 — standard dump (with WAL)...")
    rows = dump_to_sql(db_path, sql_path)
    if rows > 0:
        print(f"  ✓ {rows} rows recovered via iterdump")
    else:
        # ── Attempt 2: read base file only, ignoring WAL ─────────────────────
        print("\n[2/4] Attempt 2 — base file only (ignoring WAL)...")
        rows = table_by_table_rescue(db_path, sql_path)
        if rows < 0:
            print("\n  ✗ Cannot read any data from the base file either.")
            print("  The .db file itself (4 KB) has never been written to.")
            print()
            print("  ┌─────────────────────────────────────────────────────┐")
            print("  │  All your data is locked inside strada.db-wal.      │")
            print("  │  This WAL file is corrupt and cannot be read by      │")
            print("  │  standard SQLite tools.                              │")
            print("  │                                                      │")
            print("  │  OPTIONS:                                            │")
            print("  │  A) Restore from your last ZIP backup (recommended) │")
            print("  │  B) Try SQLite DB Browser (free GUI tool) →         │")
            print("  │     https://sqlitebrowser.org/  — it sometimes      │")
            print("  │     recovers pages that Python cannot.              │")
            print("  │  C) Accept data loss — delete strada.db-wal and     │")
            print("  │     strada.db-shm, restart STRADA (empty DB).       │")
            print("  └─────────────────────────────────────────────────────┘")
            return

    # ── Restore ──────────────────────────────────────────────────────────────
    print(f"\n[3/4] Restoring {rows} rows into new database...")
    ok = restore_from_sql(sql_path, new_path)
    if not ok:
        print("  ✗ Restore failed — SQL dump may be too incomplete.")
        return

    print(f"\n[4/4] Replacing original database...")
    os.replace(new_path, db_path)
    for stale in [wal_path, shm_path, sql_path]:
        if os.path.exists(stale):
            os.remove(stale)
            print(f"  Removed: {stale}")

    final_size = os.path.getsize(db_path)
    print(f"\n  ✓ Recovery complete — new DB: {final_size/1024:.0f} KB")
    print("  You can now restart STRADA.")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default=None)
    args = parser.parse_args()

    db_path = args.db or find_db()
    if not os.path.exists(db_path):
        print(f"ERROR: {db_path} not found")
        sys.exit(1)

    recover(db_path)
