"""
m105_dc_relations.py
====================
DC-DC relations by layer (F-06 R-3, SPEC-dc-readiness.md §5).

dc_relation_refinements   project layer of the DC-DC relations (add / remove / reweight), with the
                          readiness condition of a precedence relation

Idempotent.
"""
import logging

from migrations._dialect import table_exists

MIGRATION_ID = "m105_dc_relations"
DEPENDS_ON = ["m104_readiness"]
log = logging.getLogger("strada.migrations")


def run(engine) -> dict:
    from core.models.readiness import DCRelationRefinement
    done = []
    with engine.begin() as conn:
        if table_exists(conn, "projects") and not table_exists(conn, DCRelationRefinement.__tablename__):
            DCRelationRefinement.__table__.create(conn, checkfirst=True)
            done.append(DCRelationRefinement.__tablename__)
    return {"migration": MIGRATION_ID, "done": done}


upgrade = run
