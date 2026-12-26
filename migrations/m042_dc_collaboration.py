from sqlalchemy import inspect as sa_inspect
"""
m042 — DC Collaboration: traceability and analyst assignment on DOMActivation

Ajoute sur dom_activations :
  - assigned_to   (FK → users) : analyste responsable du DC
  - assigned_by   (FK → users) : qui a fait l'assignation
  - assigned_at   (TIMESTAMP)   : quand
  - created_by    (FK → users) : who activated this DC
  - updated_by    (FK → users) : dernier modificateur
  - updated_at    (TIMESTAMP)   : last modification

Ajoute sur project_edges (scores matrices) :
  - created_by    (FK → users)
  - updated_by    (FK → users)

Ajoute sur dc_state_indicators :
  - updated_by    (FK → users)
"""

from sqlalchemy import text


def run(engine) -> str:
    with engine.connect() as conn:

        # ── dom_activations ─────────────────────────────────────────────────
        cols_da = {c["name"] for c in sa_inspect(conn).get_columns("dom_activations")}

        for col, ddl in [
            ("assigned_to", "INTEGER REFERENCES users(id)"),
            ("assigned_by", "INTEGER REFERENCES users(id)"),
            ("assigned_at", "DATETIME"),
            ("created_by",  "INTEGER REFERENCES users(id)"),
            ("updated_by",  "INTEGER REFERENCES users(id)"),
            ("updated_at",  "DATETIME"),
        ]:
            if col not in cols_da:
                conn.execute(text(f"ALTER TABLE dom_activations ADD COLUMN {col} {ddl}"))

        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_dom_activations_assigned_to "
            "ON dom_activations(assigned_to)"
        ))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_dom_activations_project_assigned "
            "ON dom_activations(project_id, assigned_to)"
        ))

        # ── project_edges ────────────────────────────────────────────────────
        cols_pe = {c["name"] for c in sa_inspect(conn).get_columns("project_edges")}
        for col, ddl in [
            ("created_by", "INTEGER REFERENCES users(id)"),
            ("updated_by", "INTEGER REFERENCES users(id)"),
        ]:
            if col not in cols_pe:
                conn.execute(text(f"ALTER TABLE project_edges ADD COLUMN {col} {ddl}"))

        # ── dc_state_indicators ──────────────────────────────────────────────
        cols_dsi = {c["name"] for c in sa_inspect(conn).get_columns("dc_state_indicators")}
        if "updated_by" not in cols_dsi:
            conn.execute(text(
                "ALTER TABLE dc_state_indicators ADD COLUMN updated_by INTEGER REFERENCES users(id)"
            ))

        conn.commit()

    return "m042: DC traceability added (assigned_to, created_by, updated_by) on dom_activations, project_edges, dc_state_indicators"
