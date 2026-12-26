"""Remove the rows an old delete left behind: passages whose document no longer exists, evidence links whose run no
longer exists, RACI rows whose person no longer exists. Nothing on any screen leads to them.

Stop STRADA first, then from the STRADA folder:
    python scripts/clean_orphans.py            count only
    python scripts/clean_orphans.py --apply    back up the database next to it, then remove
"""
import argparse
import os
import sqlite3
import sys
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

# (table, column, parent): a row whose reference leads nowhere
ORPHANS = (("evidence_links", "analysis_run_id", "analysis_runs"),
           ("document_passages", "document_id", "project_documents"),
           ("citizenship_raci", "stakeholder_id", "stakeholders"))


def find(conn) -> dict:
    return {t: [r[0] for r in conn.execute(
        f"SELECT id FROM {t} WHERE {c} IS NOT NULL AND {c} NOT IN (SELECT id FROM {p})")] for t, c, p in ORPHANS}


def clean(db_path: str) -> dict:
    """Remove the orphans, with whatever still points at them released (core.cascade). One transaction."""
    from sqlalchemy import create_engine, event
    from sqlalchemy.orm import Session
    from core.cascade import delete_rows
    with sqlite3.connect(db_path) as conn:
        found = find(conn)
    engine = create_engine(f"sqlite:///{db_path}")
    event.listen(engine, "connect", lambda c, _: c.execute("PRAGMA foreign_keys=ON"))
    counts: dict = {}
    with Session(engine) as db:
        for table, ids in found.items():
            delete_rows(db, table, ids, counts=counts)
        db.commit()
    engine.dispose()
    return counts


def backup(db_path: str) -> str:
    target = f"{db_path}.before_clean_{datetime.now():%Y-%m-%d_%H%M%S}"
    with sqlite3.connect(db_path) as src, sqlite3.connect(target) as dst:
        src.backup(dst)
    return target


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Remove rows left behind by old deletes")
    ap.add_argument("--db", default=os.path.join(ROOT, "db", "strada.db"))
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    if not os.path.exists(args.db):
        sys.exit(f"Database not found: {args.db}")
    with sqlite3.connect(args.db) as c:
        rows = {t: len(ids) for t, ids in find(c).items()}
    print("Orphans:", rows)
    if args.apply and any(rows.values()):
        print("Backup:", backup(args.db))
        print("Removed:", clean(args.db))
