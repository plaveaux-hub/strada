"""
m076 — Versioning catalogue: diff_json on node_history.

Adds:
  node_history : diff_json TEXT — JSON dict of {field: [old, new]} for each changed field
  project_nodes: version_tag VARCHAR(30) — analyst-defined formal version tag (v1.0, Q1-2026…)
"""
from sqlalchemy import text


def upgrade(engine) -> str:
    with engine.begin() as conn:
        from migrations._dialect import add_column
        add_column(conn, "node_history", "diff_json", "TEXT")
        add_column(conn, "project_nodes", "version_tag", "VARCHAR(30)")
    return "m076 upgrade: diff_json on node_history, version_tag on project_nodes"


def downgrade(engine) -> str:
    from migrations._dialect import is_sqlite
    if is_sqlite(engine):
        return "m076 downgrade: SQLite — drop columns manually if needed"
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE node_history DROP COLUMN IF EXISTS diff_json"))
        conn.execute(text("ALTER TABLE project_nodes DROP COLUMN IF EXISTS version_tag"))
    return "m076 downgrade: OK"


run = upgrade
