"""
m096_node_carried_by.py
=======================
"Carried by" on Business Targets, Critical Capabilities and Business Processes: the person who
carries the element in the organisation. A stakeholder (no STRADA account needed) or a project member.

Idempotent: columns are added only when missing.
"""
from migrations._dialect import add_column

MIGRATION_ID = "m096_node_carried_by"
DEPENDS_ON = ["m095_current_and_target_levels"]


def run(engine) -> dict:
    done = []
    with engine.begin() as conn:
        for column in ("carried_by_stakeholder_id", "carried_by_user_id"):
            if add_column(conn, "project_nodes", column, "INTEGER"):
                done.append(f"project_nodes.{column}")
    return {"migration": MIGRATION_ID, "done": done}


upgrade = run
