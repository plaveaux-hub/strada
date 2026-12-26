"""
m032 — Tension analyst workflow columns (GAP-05, v0.22)

Adds acknowledged_at, acknowledged_by, escalated_at, escalated_by, analyst_note
to signal_tensions — enabling the full analyst workflow:
    active → acknowledged → resolved / escalated

Also adds severity column (low/medium/high) for analyst triage.
"""

from sqlalchemy import text
from sqlalchemy.engine import Engine


def run(engine: Engine) -> None:
    with engine.connect() as conn:
        # Add workflow columns — idempotent via ALTER TABLE IF NOT EXISTS pattern
        stmts = [
            # Analyst acknowledgement
            "ALTER TABLE signal_tensions ADD COLUMN acknowledged_at TIMESTAMP",
            "ALTER TABLE signal_tensions ADD COLUMN acknowledged_by VARCHAR(200)",
            # Escalation
            "ALTER TABLE signal_tensions ADD COLUMN escalated_at TIMESTAMP",
            "ALTER TABLE signal_tensions ADD COLUMN escalated_by VARCHAR(200)",
            # Free-text analyst note (separate from resolution_note)
            "ALTER TABLE signal_tensions ADD COLUMN analyst_note TEXT",
            # Severity triage
            "ALTER TABLE signal_tensions ADD COLUMN severity VARCHAR(10) DEFAULT 'medium'",
        ]
        for stmt in stmts:
            try:
                conn.execute(text(stmt))
                conn.commit()
            except Exception:
                # Column already exists — safe to ignore
                conn.rollback()

        # Index on status for dashboard queries
        try:
            conn.execute(text(
                "CREATE INDEX IF NOT EXISTS ix_signal_tensions_status "
                "ON signal_tensions(project_id, status)"
            ))
            conn.commit()
        except Exception:
            conn.rollback()


def downgrade(engine: Engine) -> None:
    # SQLite does not support DROP COLUMN — migration is effectively irreversible
    pass
