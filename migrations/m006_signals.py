"""
m006 — Signals table (v0.14 unified analytical unit).

Creates signals table and adds tracking columns to analysis_runs.
"""

from sqlalchemy import text
from migrations._dialect import pk_col, column_exists as _column_exists





def run(engine):
    added = []

    with engine.connect() as conn:
        from sqlalchemy import inspect as _insp
        tables = _insp(conn).get_table_names()

        if "signals" not in tables:
            conn.execute(text(f"""
                CREATE TABLE IF NOT EXISTS signals (
                    id {pk_col(engine)},
                    analysis_run_id INTEGER NOT NULL REFERENCES analysis_runs(id),
                    project_id INTEGER NOT NULL REFERENCES projects(id),
                    source_passage_id INTEGER REFERENCES document_passages(id),
                    raw_excerpt TEXT,
                    description TEXT NOT NULL,
                    temporality VARCHAR(20),
                    ppsd_dimension VARCHAR(10),
                    motivation VARCHAR(30),
                    direction VARCHAR(20),
                    ai_confidence VARCHAR(10),
                    dc_anchor_id VARCHAR(50),
                    dc_candidates TEXT,
                    glossary_terms_matched TEXT,
                    action_type VARCHAR(10),
                    target_level VARCHAR(5),
                    existing_node_id VARCHAR(50),
                    existing_node_type VARCHAR(20),
                    proposed_name VARCHAR(300),
                    proposed_desc TEXT,
                    parent_node_id VARCHAR(50),
                    status VARCHAR(20) DEFAULT 'proposed',
                    intensity VARCHAR(10),
                    analyst_note TEXT,
                    final_name VARCHAR(300),
                    final_desc TEXT,
                    reviewed_by VARCHAR(100),
                    reviewed_at TIMESTAMP,
                    created_node_id VARCHAR(50),
                    created_node_type VARCHAR(20),
                    applied_at TIMESTAMP,
                    applied_by VARCHAR(100),
                    application_action VARCHAR(20),
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """))
            added.append("signals table")

        # analysis_runs tracking columns
        for col, typedef in [
            ("signals_created", "INTEGER DEFAULT 0"),
            ("passages_total", "INTEGER DEFAULT 0"),
            ("passages_done", "INTEGER DEFAULT 0"),
            ("cancel_requested", "BOOLEAN DEFAULT 0"),
        ]:
            if not _column_exists(conn, "analysis_runs", col):
                conn.execute(text(
                    f"ALTER TABLE analysis_runs ADD COLUMN {col} {typedef}"
                ))
                added.append(f"analysis_runs.{col}")

        conn.commit()

    return f"{len(added)} changes" if added else "already up to date"
