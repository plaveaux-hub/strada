"""
m073 — Catalogue drift: stale flags on project_edges and work_annotations,
        change tracking on project_nodes.

Adds:
  project_edges     : stale BOOL, stale_since DATETIME, stale_reason VARCHAR(200)
  work_annotations  : stale BOOL, stale_since DATETIME
  project_nodes     : last_catalogue_change DATETIME, catalogue_change_summary TEXT
"""
from sqlalchemy import text


def upgrade(engine) -> str:
    from migrations._dialect import is_sqlite

    with engine.begin() as conn:
        from migrations._dialect import add_column
        ts, false = ("DATETIME", "0") if is_sqlite(engine) else ("TIMESTAMP", "FALSE")
        add_column(conn, "project_edges", "stale", f"BOOLEAN DEFAULT {false}")
        add_column(conn, "project_edges", "stale_since", ts)
        add_column(conn, "project_edges", "stale_reason", "VARCHAR(200)")
        add_column(conn, "work_annotations", "stale", f"BOOLEAN DEFAULT {false}")
        add_column(conn, "work_annotations", "stale_since", ts)
        add_column(conn, "project_nodes", "last_catalogue_change", ts)
        add_column(conn, "project_nodes", "catalogue_change_summary", "TEXT")

        conn.execute(text("""
            CREATE INDEX IF NOT EXISTS ix_project_edges_stale
            ON project_edges (project_id, stale)
        """))
        conn.execute(text("""
            CREATE INDEX IF NOT EXISTS ix_work_annotations_stale
            ON work_annotations (project_id, stale)
        """))

    return "m073 upgrade: catalogue drift stale columns added"


def downgrade(engine) -> str:
    from migrations._dialect import is_sqlite
    if is_sqlite(engine):
        return "m073 downgrade: SQLite — drop columns manually if needed"
    with engine.begin() as conn:
        for col in ("stale", "stale_since", "stale_reason"):
            conn.execute(text(f"ALTER TABLE project_edges DROP COLUMN IF EXISTS {col}"))
        for col in ("stale", "stale_since"):
            conn.execute(text(f"ALTER TABLE work_annotations DROP COLUMN IF EXISTS {col}"))
        for col in ("last_catalogue_change", "catalogue_change_summary"):
            conn.execute(text(f"ALTER TABLE project_nodes DROP COLUMN IF EXISTS {col}"))
    return "m073 downgrade: OK"


run = upgrade
