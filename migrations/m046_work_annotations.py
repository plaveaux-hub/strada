"""
m046 — WorkAnnotation: annotations & messages inter-utilisateurs

Creates the work_annotations table. Each annotation is attached to a
business object (signal, edge, dc_anchor, re_staging, etc.) through an
(object_type, object_id) pair. Annotations can be:
  - note        : personal remark / to-do
  - question    : question en suspens (pending)
  - message     : message addressed to one or more @users

Messages generate existing ProjectNotification records (type='annotation_mention').
"""

from sqlalchemy import text
from migrations._dialect import pk_col


def run(engine) -> str:
    with engine.connect() as conn:
        from migrations._dialect import table_names
        tables = table_names(conn)

        if "work_annotations" not in tables:
            conn.execute(text(f"""
                CREATE TABLE work_annotations (
                    id              {pk_col(engine)},
                    project_id      INTEGER NOT NULL REFERENCES projects(id),
                    object_type     TEXT    NOT NULL,
                    object_id       TEXT    NOT NULL,
                    annotation_type TEXT    NOT NULL DEFAULT 'note',
                    body            TEXT    NOT NULL,
                    author_id       INTEGER NOT NULL REFERENCES users(id),
                    resolved        INTEGER NOT NULL DEFAULT 0,
                    resolved_by     INTEGER REFERENCES users(id),
                    resolved_at     TIMESTAMP,
                    created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    tenant_id       TEXT    DEFAULT 'default'
                )
            """))
            conn.execute(text(
                "CREATE INDEX ix_work_annotations_project ON work_annotations(project_id)"
            ))
            conn.execute(text(
                "CREATE INDEX ix_work_annotations_object  ON work_annotations(object_type, object_id)"
            ))
            conn.execute(text(
                "CREATE INDEX ix_work_annotations_author  ON work_annotations(author_id)"
            ))
            conn.commit()
            return "m046: created work_annotations table (3 indexes)"

        return "m046: work_annotations already exists — skipped"
