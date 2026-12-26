from migrations._dialect import pk_col
"""
m031 — SDRI Snapshots (v0.22)

Stores periodic SDRI (Strategic Data Risk Index) snapshots for trend analysis.
A snapshot is computed on demand and persisted — enabling the History tab
in the SDRI dashboard without a full recalculation.

One snapshot = the SDRI score + PPSD/budget/roadmap breakdown at a point in time.
Snapshots are created: on page load (if none today), on manual trigger,
or on any DC state update.

sdri_snapshots:
    project_id, snapshot_at, sdri_score (0-100),
    dimension breakdown (PPSD avg, budget ratio, roadmap ratio),
    dc_count, notes.
"""

from sqlalchemy import text
from sqlalchemy.engine import Engine


def run(engine: Engine) -> str:
    with engine.connect() as conn:
        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS sdri_snapshots (
                id              {pk_col(engine)},
                project_id      INTEGER  NOT NULL REFERENCES projects(id),
                snapshot_at     TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,

                -- Composite SDRI score (0-100, higher = more risk)
                sdri_score      REAL     NOT NULL DEFAULT 0.0,

                -- Dimension breakdown (0-100 each)
                ppsd_score      REAL     DEFAULT 0.0,   -- avg PPSD maturity gap
                budget_score    REAL     DEFAULT 0.0,   -- % unfunded/partial DCs
                roadmap_score   REAL     DEFAULT 0.0,   -- % delayed/unknown DCs

                -- Portfolio context
                dc_count        INTEGER  DEFAULT 0,     -- active DCs at snapshot time
                signal_count    INTEGER  DEFAULT 0,     -- validated signals at snapshot
                tension_count   INTEGER  DEFAULT 0,     -- active tensions

                -- Optional notes (e.g. "Post corpus run #3")
                notes           TEXT,
                tenant_id       TEXT     DEFAULT 'default'
            )
        """))

        conn.execute(text("""
            CREATE INDEX IF NOT EXISTS ix_sdri_snapshots_project
            ON sdri_snapshots(project_id)
        """))
        conn.execute(text("""
            CREATE INDEX IF NOT EXISTS ix_sdri_snapshots_at
            ON sdri_snapshots(project_id, snapshot_at DESC)
        """))

        conn.commit()
    return "created sdri_snapshots (2 indexes)"
