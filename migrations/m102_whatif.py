"""
m102_whatif.py
==============
What-If simulation mode (F-04, commissioned 17 November 2026; SPEC-what-if.md).

dc_natives          capabilities as the organisation names them (backfilled from DCMapping.ou_name)
dc_native_levels    their own current / target levels per PPSD dimension (optional)
dc_mappings.native_id   the native a mapping row belongs to (many-to-many with anchors)
dc_prerequisites    project layer of the prerequisites (taxonomy defaults live in the OWL)
whatif_scenarios    scenarios: checkpoints and mutations, never applied to live data

Idempotent.
"""
import logging

from sqlalchemy import text

from migrations._dialect import add_column, table_exists

MIGRATION_ID = "m102_whatif"
DEPENDS_ON = ["m101_dc_budget_share"]
log = logging.getLogger("strada.migrations")


def run(engine) -> dict:
    from core.models.whatif import DCNative, DCNativeLevel, DCPrerequisite, WhatIfScenario
    done = []
    with engine.begin() as conn:
        for model in (DCNative, DCNativeLevel, DCPrerequisite, WhatIfScenario):
            if not table_exists(conn, model.__tablename__):
                model.__table__.create(conn, checkfirst=True)
                done.append(model.__tablename__)
        if table_exists(conn, "dc_mappings") and add_column(conn, "dc_mappings", "native_id", "INTEGER"):
            done.append("dc_mappings.native_id")
        has_mappings = table_exists(conn, "dc_mappings")
    if has_mappings:
        n = _backfill_natives(engine)
        if n:
            done.append(f"{n} native(s) from DCMapping")
    return {"migration": MIGRATION_ID, "done": done}


def _backfill_natives(engine) -> int:
    """One native per (project, ou_name) of DCMapping; the rows point to it."""
    created = 0
    with engine.begin() as conn:
        rows = conn.execute(text(
            "SELECT DISTINCT project_id, ou_name FROM dc_mappings WHERE native_id IS NULL AND ou_name IS NOT NULL"
        )).fetchall()
        for project_id, raw in rows:
            name = (raw or "").strip()
            if not name:
                continue
            nid = conn.execute(text("SELECT id FROM dc_natives WHERE project_id = :p AND name = :n"),
                               {"p": project_id, "n": name}).scalar()
            if nid is None:
                conn.execute(text("INSERT INTO dc_natives (project_id, name, created_at, updated_at) "
                                  "VALUES (:p, :n, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"),
                             {"p": project_id, "n": name})
                nid = conn.execute(text("SELECT id FROM dc_natives WHERE project_id = :p AND name = :n"),
                                   {"p": project_id, "n": name}).scalar()
                created += 1
            conn.execute(text("UPDATE dc_mappings SET native_id = :i WHERE project_id = :p AND ou_name = :n "
                              "AND native_id IS NULL"), {"i": nid, "p": project_id, "n": raw})
    return created


upgrade = run
