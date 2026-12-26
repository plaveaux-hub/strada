from sqlalchemy import inspect as _sa_inspect
"""
m036_collection_runs — Temporal Evolution Framework (v0.30)

Creates:
  collection_runs          — named analytical periods (baseline / incremental)
  matrix_score_snapshots   — immutable point-in-time score records per period

Adds columns:
  project_nodes            — period_label, collection_run_id, temporal_status
  signals                  — collection_run_id, period_label, supersedes_signal_id
  analysis_runs            — collection_run_id
  future_projections       — baseline_run_id

Seeds:
  For each existing project, creates a default "Baseline" CollectionRun so
  existing nodes and signals are not orphaned.
"""

from sqlalchemy import text
from sqlalchemy.engine import Engine
from migrations._dialect import pk_col


def run(engine: Engine) -> str:

    with engine.connect() as conn:

        # ── 1. collection_runs ────────────────────────────────────────────
        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS collection_runs (
                id              {pk_col(engine)},
                project_id      INTEGER NOT NULL REFERENCES projects(id),
                period_label    TEXT    NOT NULL,
                run_type        TEXT    NOT NULL DEFAULT 'baseline',
                is_baseline     INTEGER NOT NULL DEFAULT 0,
                description     TEXT,
                period_start    TEXT,
                period_end      TEXT,
                baseline_run_id INTEGER REFERENCES collection_runs(id),
                status          TEXT    NOT NULL DEFAULT 'active',
                closed_at       TIMESTAMP,
                created_by      INTEGER REFERENCES users(id),
                tenant_id       TEXT    NOT NULL DEFAULT 'default',
                created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_collection_runs_project "
            "ON collection_runs(project_id)"
        ))
        conn.commit()

        # ── 2. matrix_score_snapshots ─────────────────────────────────────
        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS matrix_score_snapshots (
                id                   {pk_col(engine)},
                project_id           INTEGER NOT NULL REFERENCES projects(id),
                collection_run_id    INTEGER NOT NULL REFERENCES collection_runs(id),
                edge_id              INTEGER REFERENCES project_edges(id),
                source_type          TEXT    NOT NULL,
                source_id            TEXT    NOT NULL,
                target_type          TEXT    NOT NULL,
                target_id            TEXT    NOT NULL,
                matrix_type          TEXT    NOT NULL,
                impact               TEXT,
                current_level        TEXT,
                target_level         TEXT,
                fulfillment          TEXT,
                delta_status         TEXT,
                previous_impact      TEXT,
                previous_current     TEXT,
                previous_target      TEXT,
                previous_fulfillment TEXT,
                snapshot_at          TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                tenant_id            TEXT NOT NULL DEFAULT 'default'
            )
        """))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_score_snapshot_run "
            "ON matrix_score_snapshots(collection_run_id)"
        ))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_score_snapshot_project "
            "ON matrix_score_snapshots(project_id)"
        ))
        conn.commit()

        # ── 3. project_nodes — add temporal columns ───────────────────────
        for col, ddl in [
            ("period_label",      "TEXT"),
            ("collection_run_id", "INTEGER REFERENCES collection_runs(id)"),
            ("temporal_status",   "TEXT"),
        ]:
            existing = [c["name"] for c in _sa_inspect(conn).get_columns("project_nodes")]
            if col not in existing:
                conn.execute(text(
                    f"ALTER TABLE project_nodes ADD COLUMN {col} {ddl}"
                ))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_project_nodes_collection_run "
            "ON project_nodes(collection_run_id)"
        ))
        conn.commit()

        # ── 4. signals — add temporal columns ────────────────────────────
        for col, ddl in [
            ("collection_run_id",    "INTEGER REFERENCES collection_runs(id)"),
            ("period_label",         "TEXT"),
            ("supersedes_signal_id", "INTEGER REFERENCES signals(id)"),
        ]:
            existing = [c["name"] for c in _sa_inspect(conn).get_columns("signals")]
            if col not in existing:
                conn.execute(text(
                    f"ALTER TABLE signals ADD COLUMN {col} {ddl}"
                ))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_signals_collection_run "
            "ON signals(collection_run_id)"
        ))
        conn.commit()

        # ── 5. analysis_runs — add collection_run_id ─────────────────────
        existing = [c["name"] for c in _sa_inspect(conn).get_columns("analysis_runs")]
        if "collection_run_id" not in existing:
            conn.execute(text(
                "ALTER TABLE analysis_runs ADD COLUMN "
                "collection_run_id INTEGER REFERENCES collection_runs(id)"
            ))
        conn.commit()

        # ── 6. future_projections — add baseline_run_id ──────────────────
        existing = [c["name"] for c in _sa_inspect(conn).get_columns("future_projections")]
        if "baseline_run_id" not in existing:
            conn.execute(text(
                "ALTER TABLE future_projections ADD COLUMN "
                "baseline_run_id INTEGER REFERENCES collection_runs(id)"
            ))
        conn.commit()

        # ── 7. Seed: create default CollectionRun per existing project ────
        projects = conn.execute(text(
            "SELECT id, created_at FROM projects ORDER BY id"
        )).fetchall()

        for proj in projects:
            proj_id = proj[0]
            proj_created = proj[1]
            # Check if already seeded
            already = conn.execute(text(
                "SELECT id FROM collection_runs WHERE project_id = :pid LIMIT 1"
            ), {"pid": proj_id}).fetchone()
            if already:
                continue

            conn.execute(text("""
                INSERT INTO collection_runs
                    (project_id, period_label, run_type, is_baseline,
                     description, status, created_at, updated_at)
                VALUES
                    (:pid, 'Baseline', 'baseline', 1,
                     'Auto-created baseline from existing project data',
                     'active', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP) ON CONFLICT DO NOTHING
            """), {"pid": proj_id})

        conn.commit()

        # ── 8. Backfill: stamp existing nodes with the seeded baseline run ─
        conn.execute(text("""
            UPDATE project_nodes
            SET
                collection_run_id = (
                    SELECT cr.id FROM collection_runs cr
                    WHERE cr.project_id = project_nodes.project_id
                      AND cr.is_baseline = true
                    ORDER BY cr.id LIMIT 1
                ),
                period_label = 'Baseline',
                temporal_status = 'unchanged'
            WHERE collection_run_id IS NULL
        """))

        # ── 9. Backfill: stamp existing signals ───────────────────────────
        conn.execute(text("""
            UPDATE signals
            SET
                collection_run_id = (
                    SELECT cr.id FROM collection_runs cr
                    WHERE cr.project_id = signals.project_id
                      AND cr.is_baseline = true
                    ORDER BY cr.id LIMIT 1
                ),
                period_label = 'Baseline'
            WHERE collection_run_id IS NULL
        """))

        # ── 10. Backfill: stamp existing analysis_runs ────────────────────
        conn.execute(text("""
            UPDATE analysis_runs
            SET collection_run_id = (
                SELECT cr.id FROM collection_runs cr
                WHERE cr.project_id = analysis_runs.project_id
                  AND cr.is_baseline = true
                ORDER BY cr.id LIMIT 1
            )
            WHERE collection_run_id IS NULL
        """))

        conn.commit()

    return (
        "collection_runs + matrix_score_snapshots created; "
        "temporal fields added to project_nodes, signals, analysis_runs, future_projections; "
        "existing data stamped with auto-generated baseline CollectionRun"
    )
