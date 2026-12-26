"""
m103_partial_structure.py
=========================
Partial structure (F-07, SPEC-partial-structure.md).

project_nodes.is_dummy   a CC or BP standing for capabilities / processes not modelled yet
edge_moves               log of matrix links re-pointed from one node to another

Idempotent.
"""
import logging

from migrations._dialect import add_column, is_sqlite, table_exists

MIGRATION_ID = "m103_partial_structure"
DEPENDS_ON = ["m102_whatif"]
log = logging.getLogger("strada.migrations")


def run(engine) -> dict:
    from core.models.structure import EdgeMove
    false = "0" if is_sqlite(engine) else "FALSE"
    done = []
    with engine.begin() as conn:
        if add_column(conn, "project_nodes", "is_dummy", f"BOOLEAN NOT NULL DEFAULT {false}"):
            done.append("project_nodes.is_dummy")
        if table_exists(conn, "projects") and not table_exists(conn, EdgeMove.__tablename__):
            EdgeMove.__table__.create(conn, checkfirst=True)
            done.append(EdgeMove.__tablename__)
    return {"migration": MIGRATION_ID, "done": done}


upgrade = run
