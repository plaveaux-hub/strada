"""
m123_ruptures_and_levers.py
===========================
V75-3 (SPEC-rupture-tensions-and-levers): rupture, exposure, recovery and enablement tensions, and levers on
signals.

1. `signal_tensions` gains `native_id`, `parent_tension_id`, `level_before` / `level_after` (component),
   `effective_before` / `effective_after` (DC effective level), `occurred_on` and `expected_recovery_on`.
2. `signals` gains `lever` (budget / roadmap): a signal stored with `ppsd_dimension` budget or roadmap is a lever
   signal — the value moves to `lever` and `ppsd_dimension` becomes NULL (Budget and Roadmap are levers acting on a
   DC, not components of it).
Idempotent.
"""
from sqlalchemy import text

from migrations._dialect import add_column, table_exists

MIGRATION_ID = "m123_ruptures_and_levers"
DEPENDS_ON = ["m122_signal_dc_targets"]

TENSION_COLUMNS = [("native_id", "INTEGER REFERENCES dc_natives(id) ON DELETE SET NULL"),
                   ("parent_tension_id", "INTEGER REFERENCES signal_tensions(id) ON DELETE CASCADE"),
                   ("level_before", "VARCHAR(20)"), ("level_after", "VARCHAR(20)"),
                   ("effective_before", "VARCHAR(20)"), ("effective_after", "VARCHAR(20)"),
                   ("occurred_on", "VARCHAR(10)"), ("expected_recovery_on", "VARCHAR(10)")]


def run(engine) -> dict:
    done = []
    with engine.begin() as conn:
        if table_exists(conn, "signal_tensions"):
            for name, ddl in TENSION_COLUMNS:
                if add_column(conn, "signal_tensions", name, ddl):
                    done.append(f"signal_tensions.{name}")
            for col in ("native_id", "parent_tension_id"):
                conn.execute(text(f"CREATE INDEX IF NOT EXISTS ix_signal_tensions_{col} ON signal_tensions ({col})"))
        if table_exists(conn, "signals"):
            if add_column(conn, "signals", "lever", "VARCHAR(10)"):
                done.append("signals.lever")
            n = conn.execute(text("UPDATE signals SET lever = ppsd_dimension, ppsd_dimension = NULL "
                                  "WHERE ppsd_dimension IN ('budget', 'roadmap')")).rowcount
            if n:
                done.append(f"lever signals moved: {n}")
    return {"migration": MIGRATION_ID, "done": done}


upgrade = run
