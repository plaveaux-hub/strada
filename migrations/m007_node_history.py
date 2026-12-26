"""
m007 — Node history table.

Version tracking for project nodes (BT, CC, BP, DC, RE).
"""

from sqlalchemy import text
from migrations._dialect import pk_col


def run(engine):
    with engine.connect() as conn:
        tables = engine.dialect.get_table_names(conn)
        if "node_history" in tables:
            return "already exists"

        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS node_history (
                id {pk_col(engine)},
                node_id INTEGER NOT NULL REFERENCES project_nodes(id) ON DELETE CASCADE,
                project_id INTEGER NOT NULL REFERENCES projects(id),
                version INTEGER NOT NULL,
                name VARCHAR(500) NOT NULL,
                description TEXT,
                parent_id INTEGER,
                status VARCHAR(50),
                change_type VARCHAR(20) NOT NULL,
                change_reason TEXT,
                changed_by VARCHAR(200),
                changed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(node_id, version)
            )
        """))
        conn.commit()

    return "created node_history table"
