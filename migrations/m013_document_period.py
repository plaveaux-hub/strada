"""
m013 — Document period fields (v0.16.3)

Adds three columns to `project_documents` to capture the temporal context
of each document:

  document_date    VARCHAR(20)  — when the document was produced/approved
                                  e.g. "2026", "2026-Q4", "2026-11"

  coverage_start   VARCHAR(20)  — start of the period the document covers
                                  e.g. "2027", "2027-Q3", "2027-07"

  coverage_end     VARCHAR(20)  — end of the period the document covers
                                  e.g. "2029", "2029-Q2", "2029-06"

document_status is NOT stored — it is computed at display time:
  Past     : today > coverage_end
  In-Force : coverage_start <= today <= coverage_end
  Planned  : today < coverage_start
  Unknown  : coverage_start or coverage_end absent
"""


def run(engine):
    from sqlalchemy import text, inspect as _insp
    real_engine = engine.get_engine() if hasattr(engine, 'get_engine') else engine
    with real_engine.connect() as conn:
        existing = [c["name"] for c in _insp(conn).get_columns("project_documents")]
        added = []
        for col, definition in [
            ("document_date",   "VARCHAR(20)"),
            ("coverage_start",  "VARCHAR(20)"),
            ("coverage_end",    "VARCHAR(20)"),
        ]:
            if col not in existing:
                conn.execute(text(f"ALTER TABLE project_documents ADD COLUMN {col} {definition}"))
                added.append(col)
        conn.commit()
    return f"added: {added}" if added else "columns already present — skipped"
