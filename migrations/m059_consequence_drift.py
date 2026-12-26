"""
m059_consequence_drift — DOM-DL Consequence Projection & Drift Monitoring (WP10)

Creates:
  consequence_projections — theory of change at validation time
  drift_events            — detected deviations (Type 1/2/3)

No existing tables modified. Idempotent.
"""

from sqlalchemy import text
from sqlalchemy.engine import Engine
from migrations._dialect import pk_col


def run(engine: Engine) -> str:

    with engine.connect() as conn:

        # ── 1. consequence_projections ────────────────────────────────────
        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS consequence_projections (
                id                    {pk_col(engine)},
                case_id               INTEGER NOT NULL UNIQUE
                                              REFERENCES decision_cases(id),
                validation_record_id  INTEGER REFERENCES validation_records(id),

                -- Projection dimensions (JSON)
                capability_maturity   TEXT,
                tension_resolution    TEXT,
                resource_consumption  TEXT,
                feature_unlocks       TEXT,
                timeline              TEXT,
                drift_thresholds      TEXT,

                -- Monitoring
                horizon_date          TIMESTAMP,
                monitoring_frequency  INTEGER NOT NULL DEFAULT 30,
                last_checked_at       TIMESTAMP,

                -- Status
                is_active             INTEGER NOT NULL DEFAULT 1,
                closed_at             TIMESTAMP,
                closed_reason         TEXT,

                -- Audit
                tenant_id             TEXT NOT NULL DEFAULT 'default',
                created_by            INTEGER REFERENCES users(id),
                created_at            TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at            TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_consequence_projections_case "
            "ON consequence_projections(case_id)"
        ))
        conn.commit()

        # ── 2. drift_events ───────────────────────────────────────────────
        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS drift_events (
                id                      {pk_col(engine)},
                projection_id           INTEGER NOT NULL
                                                REFERENCES consequence_projections(id),
                case_id                 INTEGER NOT NULL
                                                REFERENCES decision_cases(id),

                -- Classification
                drift_type              TEXT    NOT NULL,
                severity                TEXT    NOT NULL DEFAULT 'medium',
                status                  TEXT    NOT NULL DEFAULT 'detected',

                -- What drifted
                affected_dimension      TEXT,
                affected_entity_id      TEXT,
                affected_entity_label   TEXT,

                -- Values
                projected_value         TEXT,
                observed_value          TEXT,
                deviation_magnitude     REAL,

                -- Human response
                description             TEXT,
                root_cause              TEXT,
                corrective_action       TEXT,
                assessed_by             INTEGER REFERENCES users(id),
                assessed_at             TIMESTAMP,
                resolved_at             TIMESTAMP,

                -- Re-evaluation trigger
                re_evaluation_triggered INTEGER NOT NULL DEFAULT 0,
                re_evaluation_result    TEXT,

                -- Detection metadata
                detected_at             TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                detected_by             TEXT     NOT NULL DEFAULT 'system',

                -- Audit
                tenant_id               TEXT NOT NULL DEFAULT 'default',
                created_at              TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at              TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_drift_events_projection "
            "ON drift_events(projection_id)"
        ))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_drift_events_case "
            "ON drift_events(case_id)"
        ))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_drift_events_status "
            "ON drift_events(status)"
        ))
        conn.commit()

    return (
        "m059_consequence_drift: created consequence_projections, drift_events "
        "with all indexes — no existing tables modified"
    )
