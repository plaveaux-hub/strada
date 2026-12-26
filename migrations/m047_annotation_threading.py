from sqlalchemy import inspect as _sa_inspect
"""
m047 — WorkAnnotation threading + object label

Adds two columns to work_annotations:
  parent_id    : INT nullable — points to the root annotation of a thread.
                 NULL = root message. Non-null = reply.
  object_label : TEXT nullable — human-readable description of the topic object
                 (e.g. "Signal: Data quality degradation", "Edge: CC01 → BP03").
                 Stored at creation time so the label is preserved even if the
                 object is later renamed or deleted.

These columns are additive and non-destructive. Existing annotations remain as
root messages (parent_id = NULL).
"""

from sqlalchemy import text


def run(engine) -> str:
    with engine.connect() as conn:
        cols = [c["name"] for c in _sa_inspect(conn).get_columns("work_annotations")]

        added = []

        if "parent_id" not in cols:
            conn.execute(text(
                "ALTER TABLE work_annotations ADD COLUMN parent_id INTEGER REFERENCES work_annotations(id)"
            ))
            added.append("parent_id")

        if "object_label" not in cols:
            conn.execute(text(
                "ALTER TABLE work_annotations ADD COLUMN object_label TEXT"
            ))
            added.append("object_label")

        if added:
            # Index for thread lookup
            conn.execute(text(
                "CREATE INDEX IF NOT EXISTS ix_work_annotations_parent "
                "ON work_annotations(parent_id)"
            ))

        conn.commit()

    if added:
        return f"m047: added columns to work_annotations: {', '.join(added)}"
    return "m047: annotation threading columns already present — skipped"
