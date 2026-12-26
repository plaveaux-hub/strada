"""
m097_signal_node_assessment.py
==============================
Signals proposing a Business Target, Critical Capability or Business Process may carry the
assessment stated in the source passage: current level, target level, why, and who carries it.

Idempotent: columns are added only when missing.
"""
from migrations._dialect import add_column

MIGRATION_ID = "m097_signal_node_assessment"
DEPENDS_ON = ["m096_node_carried_by"]


def run(engine) -> dict:
    done = []
    with engine.begin() as conn:
        for column, ddl in (("assess_current_level", "VARCHAR(20)"), ("assess_current_note", "TEXT"),
                            ("assess_target_level", "VARCHAR(20)"), ("assess_target_note", "TEXT"),
                            ("assess_carried_by", "VARCHAR(160)")):
            if add_column(conn, "signals", column, ddl):
                done.append(f"signals.{column}")
    return {"migration": MIGRATION_ID, "done": done}


upgrade = run
