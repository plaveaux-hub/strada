"""
m084_cleanup_orphaned_case_children.py
=======================================
Bugfix — delete_project() (packages/projects/services/project_service.py)
never cascaded to causal_trees / causal_nodes / causal_edges /
decision_briefs / impact_triages, because those tables have no project_id
column (only case_id / tree_id chains back to decision_cases). Every past
project deletion silently left these rows behind as orphans.

SQLite's default INTEGER PRIMARY KEY (no AUTOINCREMENT keyword) reuses a
freed id once it's no longer the current max, so a brand-new decision case
created later — in the same project or a completely different one, since
decision_cases.id is a global sequence — can land on an id that an
orphaned causal_trees row still references, producing:

    sqlite3.IntegrityError: UNIQUE constraint failed:
    causal_trees.case_id, causal_trees.version

This migration is a one-time cleanup of orphans that already exist from
before the delete_project() fix. It only removes rows whose case_id (or
tree_id / node_id chain) points at a decision_cases row that no longer
exists — it never touches rows belonging to a live case.
"""

MIGRATION_ID = "m084_cleanup_orphaned_case_children"
DEPENDS_ON   = ["m083_domdl_adh_calculations"]


def run(engine) -> dict:
    """Entry point expected by migrations/runner.py."""
    with engine.connect() as conn:
        counts = up(conn)
    return {"status": "ok", "deleted": counts}


def up(conn) -> dict:
    from sqlalchemy import text as _text
    import logging
    log = logging.getLogger("strada.migrations")

    counts = {}
    statements = [
        ("causal_edges", """
            DELETE FROM causal_edges WHERE source_node_id IN (
                SELECT id FROM causal_nodes WHERE tree_id IN (
                    SELECT id FROM causal_trees WHERE case_id NOT IN (
                        SELECT id FROM decision_cases
                    )
                )
            ) OR target_node_id IN (
                SELECT id FROM causal_nodes WHERE tree_id IN (
                    SELECT id FROM causal_trees WHERE case_id NOT IN (
                        SELECT id FROM decision_cases
                    )
                )
            )
        """),
        ("causal_nodes", """
            DELETE FROM causal_nodes WHERE tree_id IN (
                SELECT id FROM causal_trees WHERE case_id NOT IN (
                    SELECT id FROM decision_cases
                )
            )
        """),
        ("causal_trees", """
            DELETE FROM causal_trees WHERE case_id NOT IN (
                SELECT id FROM decision_cases
            )
        """),
        ("decision_briefs", """
            DELETE FROM decision_briefs WHERE case_id NOT IN (
                SELECT id FROM decision_cases
            )
        """),
        ("impact_triages", """
            DELETE FROM impact_triages WHERE case_id NOT IN (
                SELECT id FROM decision_cases
            )
        """),
    ]
    for table, sql in statements:
        try:
            result = conn.execute(_text(sql))
            counts[table] = result.rowcount if result.rowcount is not None else 0
        except Exception as e:
            log.warning("m084: skipped %s (%s)", table, e)
            counts[table] = 0
    conn.commit()
    log.info("m084: cleaned up orphaned decision-case children: %s", counts)
    return counts


def down(conn) -> None:
    """No-op — deleted orphan rows are not recoverable, and shouldn't be."""
    pass
