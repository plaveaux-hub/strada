"""
m026 — Signal.glossary_term_id + use_glossary_grounding columns.
"""

from sqlalchemy import text, inspect as _insp
from sqlalchemy.engine import Engine


def run(engine: Engine) -> str:
    with engine.connect() as conn:
        sig_cols = {c["name"] for c in _insp(conn).get_columns("signals")}
        run_cols = {c["name"] for c in _insp(conn).get_columns("analysis_runs")}
        added = []

        if "glossary_term_id" not in sig_cols:
            conn.execute(text(
                "ALTER TABLE signals ADD COLUMN glossary_term_id INTEGER REFERENCES glossary_terms(id)"
            ))
            added.append("glossary_term_id")

        if "use_glossary_grounding" not in sig_cols:
            conn.execute(text(
                "ALTER TABLE signals ADD COLUMN use_glossary_grounding INTEGER DEFAULT 0"
            ))
            added.append("use_glossary_grounding")

        if "glossary_grounding_enabled" not in run_cols:
            conn.execute(text(
                "ALTER TABLE analysis_runs ADD COLUMN glossary_grounding_enabled INTEGER DEFAULT 1"
            ))
            added.append("analysis_runs.glossary_grounding_enabled")

        conn.commit()

    return f"added columns: {', '.join(added)}" if added else "columns already present — skipped"
