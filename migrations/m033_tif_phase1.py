"""
m033 — Temporal Intelligence Framework Phase 1 (v0.23)

Creates: signal_revisions, future_projections, dc_performance_windows
Adds: projects.tif_window_n
"""

from sqlalchemy import text
from sqlalchemy.engine import Engine
from migrations._dialect import pk_col


def run(engine: Engine) -> str:
    pk = pk_col(engine)

    with engine.connect() as conn:

        # signal_revisions
        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS signal_revisions (
                id               {pk},
                signal_id        INTEGER   NOT NULL REFERENCES signals(id),
                project_id       INTEGER   NOT NULL REFERENCES projects(id),
                revised_at       TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                revised_by       INTEGER   REFERENCES users(id),
                revision_type    TEXT      NOT NULL,
                field_changed    TEXT      NOT NULL,
                old_value        TEXT,
                new_value        TEXT,
                knowledge_date   TIMESTAMP,
                revision_reason  TEXT,
                tenant_id        TEXT      DEFAULT 'default'
            )
        """))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_signal_revisions_signal "
            "ON signal_revisions(signal_id)"
        ))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_signal_revisions_project "
            "ON signal_revisions(project_id, revised_at)"
        ))
        conn.commit()

        # future_projections
        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS future_projections (
                id               {pk},
                project_id       INTEGER   NOT NULL REFERENCES projects(id),
                dc_anchor_id     TEXT      NOT NULL,
                projected_at     TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                analyst_id       INTEGER   REFERENCES users(id),
                horizon_periods  INTEGER   NOT NULL DEFAULT 2,
                horizon_date     TIMESTAMP,
                projected_state  TEXT      NOT NULL,
                projection_basis TEXT,
                realized_state   TEXT,
                realized_at      TIMESTAMP,
                accuracy_score   REAL,
                baseline_run_id  INTEGER   REFERENCES collection_runs(id),
                tenant_id        TEXT      DEFAULT 'default',
                created_at       TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_future_projections_dc "
            "ON future_projections(project_id, dc_anchor_id)"
        ))
        conn.commit()

        # dc_performance_windows
        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS dc_performance_windows (
                id                         {pk},
                project_id                 INTEGER   NOT NULL REFERENCES projects(id),
                dc_anchor_id               TEXT      NOT NULL,
                computed_at                TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                window_n                   INTEGER   NOT NULL,
                predictive_accuracy        REAL,
                stability_index            REAL,
                silent_drift               INTEGER   DEFAULT 0,
                factual_revision_rate      REAL,
                interpretive_revision_rate REAL,
                response_velocity_days     REAL,
                decision_count             INTEGER,
                effective_decisions        INTEGER,
                tenant_id                  TEXT      DEFAULT 'default'
            )
        """))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_dcpw_project_dc "
            "ON dc_performance_windows(project_id, dc_anchor_id)"
        ))
        conn.commit()

        # projects.tif_window_n
        try:
            conn.execute(text(
                "ALTER TABLE projects ADD COLUMN tif_window_n INTEGER DEFAULT 4"
            ))
            conn.commit()
        except Exception:
            conn.rollback()

    return "m033: signal_revisions + future_projections + dc_performance_windows created"
