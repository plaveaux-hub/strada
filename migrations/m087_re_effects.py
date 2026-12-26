"""
m087_re_effects.py
==================
``re_effects``: what a Realization is expected to do to a capability (L1, L2 or L3), per PPSD
dimension, with progressive refinement (a revision is a new row, the previous one is closed),
a baseline frozen at approval, and room for the verification recorded after delivery.
Idempotent: creates the table only when missing.
"""
import logging

from sqlalchemy import text

from migrations._dialect import pk_col, table_exists

MIGRATION_ID = "m087_re_effects"
DEPENDS_ON = ["m086_re_plan"]
log = logging.getLogger("strada.migrations")


def run(engine) -> dict:
    with engine.connect() as conn:
        if table_exists(conn, "re_effects"):
            return {"status": "skipped", "reason": "already applied"}
        conn.execute(text(f"""
            CREATE TABLE re_effects (
                id {pk_col(engine)},
                project_id INTEGER NOT NULL REFERENCES projects(id),
                re_node_id INTEGER NOT NULL REFERENCES project_nodes(id),
                dom_node_id VARCHAR(50) NOT NULL REFERENCES dom_nodes(id),
                dimension VARCHAR(10) NOT NULL CHECK (dimension IN ('people','process','system','data')),
                from_level VARCHAR(10) CHECK (from_level IS NULL OR from_level IN ('absent','basic','on_par','leading')),
                to_level VARCHAR(10) NOT NULL CHECK (to_level IN ('absent','basic','on_par','leading')),
                effect_label VARCHAR(10), effect_date DATE,
                revision INTEGER NOT NULL DEFAULT 1,
                superseded_at TIMESTAMP,
                source VARCHAR(20), reason VARCHAR(300),
                baseline_level VARCHAR(10), baseline_date DATE,
                verified_at TIMESTAMP, verified_by INTEGER REFERENCES users(id),
                verified_level VARCHAR(10), verification_note VARCHAR(500),
                created_by INTEGER REFERENCES users(id),
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_re_effects_project ON re_effects (project_id)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_re_effects_re ON re_effects (re_node_id)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_re_effects_dom ON re_effects (dom_node_id)"))
        conn.commit()
    return {"status": "ok", "created": ["re_effects"]}
