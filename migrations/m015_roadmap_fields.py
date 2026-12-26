"""
m015 — Roadmap fields on project_nodes (v0.17)

Adds 4 columns to `project_nodes`:
  roadmap_status   VARCHAR(20)  — Planned / In Progress / Done / On Hold
  roadmap_start    VARCHAR(10)  — "2026-Q1" or "2026"
  roadmap_end      VARCHAR(10)  — "2027-Q2" or "2027"
  roadmap_notes    TEXT         — free-text context
"""


_COLUMNS = [
    ("roadmap_status", "VARCHAR(20)"),
    ("roadmap_start",  "VARCHAR(10)"),
    ("roadmap_end",    "VARCHAR(10)"),
    ("roadmap_notes",  "TEXT"),
]


def run(engine):
    conn = engine.raw_connection()
    cur  = conn.cursor()
    for col, defn in _COLUMNS:
        # col and defn are hardcoded constants — no user input involved.
        # ALTER TABLE does not support parameter binding for identifiers,
        # so string concatenation is used intentionally here.
        sql = "ALTER TABLE project_nodes ADD COLUMN " + col + " " + defn
        try:
            cur.execute(sql)
        except Exception:
            pass  # column already exists — idempotent
    conn.commit()
    conn.close()
