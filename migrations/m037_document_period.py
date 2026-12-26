from sqlalchemy import inspect as _sa_inspect
"""
m037_document_period — Add collection_run_id + period_label to project_documents (v0.30.3)

Backfills: existing documents get period_label from the project's baseline CollectionRun.
"""

from sqlalchemy import text
from sqlalchemy.engine import Engine


def run(engine: Engine) -> str:
    with engine.connect() as conn:

        # 1. Add columns if missing
        existing = [c["name"] for c in _sa_inspect(conn).get_columns("project_documents")]

        if "collection_run_id" not in existing:
            conn.execute(text(
                "ALTER TABLE project_documents ADD COLUMN "
                "collection_run_id INTEGER REFERENCES collection_runs(id)"
            ))
        if "period_label" not in existing:
            conn.execute(text(
                "ALTER TABLE project_documents ADD COLUMN period_label TEXT"
            ))

        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_project_documents_collection_run "
            "ON project_documents(collection_run_id)"
        ))
        conn.commit()

        # 2. Backfill existing documents → baseline CollectionRun of their project
        conn.execute(text("""
            UPDATE project_documents
            SET
                collection_run_id = (
                    SELECT cr.id FROM collection_runs cr
                    WHERE cr.project_id = project_documents.project_id
                      AND cr.is_baseline = true
                    ORDER BY cr.id LIMIT 1
                ),
                period_label = (
                    SELECT cr.period_label FROM collection_runs cr
                    WHERE cr.project_id = project_documents.project_id
                      AND cr.is_baseline = true
                    ORDER BY cr.id LIMIT 1
                )
            WHERE collection_run_id IS NULL
        """))
        conn.commit()

    return "project_documents.collection_run_id + period_label added; existing docs stamped with baseline run"
