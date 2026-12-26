"""
m005 — Node proposals table.

AI-generated node proposals from document analysis.
"""

from sqlalchemy import text
from migrations._dialect import pk_col


def run(engine):
    with engine.connect() as conn:
        tables = engine.dialect.get_table_names(conn)
        if "node_proposals" in tables:
            return "already exists"

        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS node_proposals (
                id {pk_col(engine)},
                analysis_run_id INTEGER NOT NULL REFERENCES analysis_runs(id),
                project_id INTEGER NOT NULL REFERENCES projects(id),
                source_passage_id INTEGER REFERENCES document_passages(id),
                raw_excerpt TEXT,
                temporality VARCHAR(20),
                motivation VARCHAR(30),
                direction VARCHAR(20),
                ai_confidence VARCHAR(10),
                target_level VARCHAR(5) NOT NULL,
                action_type VARCHAR(10) NOT NULL,
                existing_node_id VARCHAR(50),
                existing_node_type VARCHAR(20),
                proposed_name VARCHAR(300),
                proposed_desc TEXT,
                parent_node_id VARCHAR(50),
                status VARCHAR(20) DEFAULT 'proposed',
                final_name VARCHAR(300),
                final_desc TEXT,
                created_node_id VARCHAR(50),
                created_node_type VARCHAR(20),
                applied_at TIMESTAMP,
                applied_by VARCHAR(100),
                application_action VARCHAR(20),
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """))
        conn.commit()

    return "created node_proposals table"
