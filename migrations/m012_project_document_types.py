"""
m012 — Per-project document type configuration (v0.16.1)
"""

from sqlalchemy import text, inspect as _insp
from migrations._dialect import pk_col


def _add_column_if_missing(conn, table, col, definition):
    cols = {c["name"] for c in _insp(conn).get_columns(table)}
    if col not in cols:
        conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {col} {definition}"))
        return True
    return False


def run(engine):
    pk = pk_col(engine)

    with engine.connect() as conn:
        # 1. project_document_types table
        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS project_document_types (
                id          {pk},
                project_id  INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                slug        VARCHAR(100) NOT NULL,
                label       VARCHAR(200) NOT NULL,
                origin      VARCHAR(50)  NOT NULL DEFAULT 'Internal',
                relevance   INTEGER      NOT NULL DEFAULT 2,
                description TEXT,
                sort_order  INTEGER      NOT NULL DEFAULT 0,
                is_active   INTEGER      NOT NULL DEFAULT 1,
                is_system   INTEGER      NOT NULL DEFAULT 0,
                created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(project_id, slug)
            )
        """))
        conn.commit()

        # 2. Add columns idempotently
        _add_column_if_missing(conn, "analysis_runs",    "doc_type_filter",           "TEXT")
        _add_column_if_missing(conn, "project_documents", "ai_suggested_type",         "VARCHAR(100)")
        _add_column_if_missing(conn, "project_documents", "ai_suggested_description",  "TEXT")
        _add_column_if_missing(conn, "project_documents", "metadata_status",            "VARCHAR(20) DEFAULT 'confirmed'")
        conn.commit()

        # 3. Back-fill
        conn.execute(text(
            "UPDATE project_documents SET metadata_status = 'confirmed' WHERE metadata_status IS NULL"
        ))
        conn.commit()

    return "project_document_types created; 4 columns added"
