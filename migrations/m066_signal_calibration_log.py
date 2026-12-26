"""
m066_signal_calibration_log — R-CAL-2

Creates the signal_calibration_log table which tracks every analyst
decision on a signal (validated / rejected / deferred) alongside the
computed readiness score at the time of the decision.

This provides the empirical feedback loop needed to:
  - measure precision by score bucket
  - detect systematic false-positive patterns
  - drive auto-calibration recommendations (R-CAL-2)
  - support decay decay escalation (R-CAL-4)

Migration is idempotent — safe to re-run.
"""

from __future__ import annotations
from sqlalchemy import text
from migrations._dialect import pk_col


def upgrade(engine) -> str:
    with engine.connect() as conn:
        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS signal_calibration_log (
                id               {pk_col(engine)},

                -- Signal context
                signal_id        INTEGER NOT NULL REFERENCES signals(id),
                project_id       INTEGER NOT NULL REFERENCES projects(id),
                analysis_run_id  INTEGER REFERENCES analysis_runs(id),

                -- Score at decision time
                readiness_score  INTEGER NOT NULL DEFAULT 0,
                score_bucket     TEXT NOT NULL DEFAULT 'low',
                -- 'alert' (>=75) | 'suggest' (>=50) | 'low' (<50)

                score_contributions  TEXT,   -- JSON: {{reason: points}}

                -- Analyst decision
                decision         TEXT NOT NULL,
                -- 'validated' | 'rejected' | 'deferred' | 'reformulated'

                rejection_reason TEXT,
                -- 'false_positive' | 'out_of_scope' | 'duplicate' |
                -- 'misclassified' | 'low_evidence' | 'other'

                -- Decision actor and timing
                decided_by       INTEGER REFERENCES users(id),
                decided_at       TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,

                -- Signal metadata at decision time (denormalised for fast analytics)
                dc_anchor_id     TEXT,
                ppsd_dimension   TEXT,
                intensity        TEXT,
                direction        TEXT,
                motivation       TEXT,
                ai_confidence    TEXT,
                signal_class     TEXT,

                tenant_id        TEXT DEFAULT 'default',

                -- Indexes for aggregation queries
                created_at       TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """))
        conn.execute(text("""
            CREATE INDEX IF NOT EXISTS
                ix_scl_project_bucket
            ON signal_calibration_log (project_id, score_bucket)
        """))
        conn.execute(text("""
            CREATE INDEX IF NOT EXISTS
                ix_scl_signal
            ON signal_calibration_log (signal_id)
        """))
        conn.execute(text("""
            CREATE INDEX IF NOT EXISTS
                ix_scl_decided_at
            ON signal_calibration_log (project_id, decided_at)
        """))
        conn.commit()
    return "m066_signal_calibration_log: table + 3 indexes created"


def downgrade(engine) -> str:
    with engine.connect() as conn:
        conn.execute(text("DROP TABLE IF EXISTS signal_calibration_log"))
        conn.commit()
    return "m066_signal_calibration_log: rolled back"

# Runner alias — STRADA migration runner expects run(engine)
run = upgrade
