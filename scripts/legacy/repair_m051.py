"""
repair_m051.py — Force re-apply m051 migration.

Run this ONCE if you see:
  sqlite3.OperationalError: no such column: document_passages.anchor_annotation

Usage:
    python scripts/repair_m051.py

This script:
1. Removes the m051 entry from _migration_history (if present)
2. Re-runs the m051 migration (idempotent — safe if columns already exist)
3. Re-marks it as applied
"""

import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import text
from core.database import engine

def main():
    print("repair_m051: checking document_passages columns...")

    with engine.connect() as conn:
        cols = [r[1] for r in conn.execute(
            text("PRAGMA table_info(document_passages)")
        ).fetchall()]
        print(f"  Existing columns: {len(cols)} total")

        missing = [c for c in
            ["ou_mentions", "anchor_candidates", "anchor_annotation",
             "attachment_parent_id", "email_chain_position", "email_meta"]
            if c not in cols]

        if not missing:
            print("  All columns already present — nothing to do.")
            return

        print(f"  Missing columns: {missing}")

        # Add missing columns
        for col in missing:
            col_type = "INTEGER" if col == "attachment_parent_id" or col == "email_chain_position" else "TEXT"
            conn.execute(text(f"ALTER TABLE document_passages ADD COLUMN {col} {col_type}"))
            print(f"  Added: {col} {col_type}")

        # Add indexes
        try:
            conn.execute(text(
                "CREATE INDEX IF NOT EXISTS ix_doc_passages_att_parent "
                "ON document_passages(attachment_parent_id)"
            ))
        except Exception: pass
        try:
            conn.execute(text(
                "CREATE INDEX IF NOT EXISTS ix_doc_passages_email_chain "
                "ON document_passages(email_chain_position)"
            ))
        except Exception: pass

        # Remove stale m051 entry from history so runner re-records it cleanly
        conn.execute(text(
            "DELETE FROM _migration_history WHERE name = 'm051_passage_semantic_fields'"
        ))

        conn.commit()
        print("  Done. Re-insert migration history entry...")

    # Re-mark as applied via runner
    from migrations.runner import _mark_applied
    _mark_applied(engine, "m051_passage_semantic_fields")
    print("  m051 marked as applied.")
    print("\nrepair_m051: complete. Restart STRADA to verify.")

if __name__ == "__main__":
    main()
