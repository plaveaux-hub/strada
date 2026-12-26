"""
m088_re_ai_proposals.py
=======================
``re_ai_proposals``: what the AI suggests about a Realization (links, effects, dates, slippage),
with quote, evidence tier, confidence, provenance and the human decision. Idempotent.
"""
import logging

from sqlalchemy import text

from migrations._dialect import pk_col, table_exists

MIGRATION_ID = "m088_re_ai_proposals"
DEPENDS_ON = ["m087_re_effects"]
log = logging.getLogger("strada.migrations")


def run(engine) -> dict:
    with engine.connect() as conn:
        if table_exists(conn, "re_ai_proposals"):
            return {"status": "skipped", "reason": "already applied"}
        boolean = "BOOLEAN DEFAULT FALSE"
        conn.execute(text(f"""
            CREATE TABLE re_ai_proposals (
                id {pk_col(engine)},
                project_id INTEGER NOT NULL REFERENCES projects(id),
                re_node_id INTEGER NOT NULL REFERENCES project_nodes(id),
                kind VARCHAR(12) NOT NULL CHECK (kind IN ('links','effects','dates','slippage')),
                payload TEXT NOT NULL, rationale TEXT, quote TEXT, evidence_ref TEXT,
                confidence VARCHAR(8) NOT NULL DEFAULT 'low' CHECK (confidence IN ('low','medium','high')),
                status VARCHAR(10) NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','accepted','rejected')),
                edited {boolean},
                decided_by INTEGER REFERENCES users(id), decided_at TIMESTAMP, decision_note VARCHAR(300),
                applied_ref TEXT,
                llm_backend VARCHAR(20), llm_model VARCHAR(100), prompt_version VARCHAR(30),
                created_by INTEGER REFERENCES users(id),
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_re_ai_proposals_project ON re_ai_proposals (project_id)"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_re_ai_proposals_re ON re_ai_proposals (re_node_id)"))
        conn.commit()
    return {"status": "ok", "created": ["re_ai_proposals"]}
