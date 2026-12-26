from migrations._dialect import pk_col
"""
m028 — Signal Tensions table (v0.21 — GAP-05)

Creates a dedicated table for signal tension pairs, replacing the fragile
JSON field approach (Signal.tension_with_signal_ids).

Each row represents a validated tension between two signals — a structural
contradiction where one signal describes reinforcement and the other
degradation on the same DC anchor, within the same project.

The JSON field on Signal is preserved for backward compatibility and
rapid lookup, but this table is the authoritative record for:
  - EXCOM dashboard tension aggregation (GAP-04)
  - Tension history and resolution tracking
  - Cross-DC propagation (v0.23 TIF)

Design decisions:
  - signal_a_id < signal_b_id enforced at application layer (uq constraint)
  - status: active / resolved / superseded
  - resolved_at / resolved_by: when an analyst acknowledges/dismisses a tension
  - resolution_note: free-text rationale for dismissal or resolution
  - Idempotent: INSERT OR IGNORE on (project_id, signal_a_id, signal_b_id)
"""

from sqlalchemy import text
from sqlalchemy.engine import Engine


def run(engine: Engine) -> str:
    with engine.connect() as conn:

        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS signal_tensions (
                id              {pk_col(engine)},
                project_id      INTEGER  NOT NULL REFERENCES projects(id),
                signal_a_id     INTEGER  NOT NULL REFERENCES signals(id),
                signal_b_id     INTEGER  NOT NULL REFERENCES signals(id),
                dc_anchor_id    TEXT     NOT NULL,

                -- Tension characterisation
                dimension_a     TEXT,        -- ppsd_dimension of signal_a
                dimension_b     TEXT,        -- ppsd_dimension of signal_b
                direction_a     TEXT,        -- reinforcement / degradation
                direction_b     TEXT,
                class_a         TEXT,        -- signal_class of signal_a
                class_b         TEXT,
                reason          TEXT,        -- human-readable description

                -- Lifecycle
                status          TEXT    NOT NULL DEFAULT 'active',
                -- active: tension unresolved
                -- resolved: analyst acknowledged and documented a resolution
                -- superseded: one signal was rejected/superseded after detection

                detected_at     TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                resolved_at     TIMESTAMP,
                resolved_by     TEXT,
                resolution_note TEXT,

                -- Audit
                tenant_id       TEXT    DEFAULT 'default',

                -- Canonical pair ordering: signal_a_id < signal_b_id always
                UNIQUE (project_id, signal_a_id, signal_b_id)
            )
        """))

        conn.execute(text("""
            CREATE INDEX IF NOT EXISTS ix_signal_tensions_project
            ON signal_tensions(project_id)
        """))
        conn.execute(text("""
            CREATE INDEX IF NOT EXISTS ix_signal_tensions_dc_anchor
            ON signal_tensions(dc_anchor_id)
        """))
        conn.execute(text("""
            CREATE INDEX IF NOT EXISTS ix_signal_tensions_signal_a
            ON signal_tensions(signal_a_id)
        """))
        conn.execute(text("""
            CREATE INDEX IF NOT EXISTS ix_signal_tensions_signal_b
            ON signal_tensions(signal_b_id)
        """))
        conn.execute(text("""
            CREATE INDEX IF NOT EXISTS ix_signal_tensions_status
            ON signal_tensions(status)
        """))

        conn.commit()

    return "created signal_tensions table (5 indexes)"
