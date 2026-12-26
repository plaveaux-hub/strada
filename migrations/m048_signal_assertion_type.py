from sqlalchemy import inspect as _sa_inspect
"""
m048 — Signal.assertion_type: distinguishes direct assertions from inferences.

Non-destructive. NULL on legacy signals (treated as inferential).
"""

from sqlalchemy import text


def run(engine) -> str:
    with engine.connect() as conn:
        cols = [c["name"] for c in _sa_inspect(conn).get_columns("signals")]

        if "assertion_type" not in cols:
            conn.execute(text(
                "ALTER TABLE signals ADD COLUMN assertion_type TEXT"
            ))
            conn.execute(text(
                "CREATE INDEX ix_signals_assertion_type ON signals(assertion_type)"
            ))
            conn.commit()
            return "m048: added assertion_type to signals"

        return "m048: assertion_type already present — skipped"
