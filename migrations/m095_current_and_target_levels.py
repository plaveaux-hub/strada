"""
m095_current_and_target_levels.py
=================================
Every constituent element carries the same pair: where the organisation stands today (current
level) and the level wanted by management (target level), each with its justification.

1. project_nodes (BT / CC / BP): current_level, current_note, target_level, target_note.
2. dc_state_indicators: current_level, current_note, commitment_note. The commitment status held
   in current_value is now computed from current_level against commitment_level.
3. Backfill: m094 turned the former observed level into a status and kept that level in the
   journal. It is copied back into current_level, so nothing entered before m094 is lost.

Idempotent: columns are added only when missing; the backfill only fills empty current_level.
"""
from sqlalchemy import text

from migrations._dialect import add_column

MIGRATION_ID = "m095_current_and_target_levels"
DEPENDS_ON = ["m094_commitment_levels"]


def run(engine) -> dict:
    done = []
    with engine.begin() as conn:
        for table, column, ddl in (
            ("project_nodes", "current_level", "VARCHAR(20)"), ("project_nodes", "current_note", "TEXT"),
            ("project_nodes", "target_level", "VARCHAR(20)"), ("project_nodes", "target_note", "TEXT"),
            ("dc_state_indicators", "current_level", "VARCHAR(20)"),
            ("dc_state_indicators", "current_note", "TEXT"),
            ("dc_state_indicators", "commitment_note", "TEXT"),
        ):
            if add_column(conn, table, column, ddl):
                done.append(f"{table}.{column}")

        rows = conn.execute(text(
            "SELECT i.id, h.previous_value FROM dc_state_indicators i JOIN dc_state_history h "
            "ON h.project_id = i.project_id AND h.dc_anchor_id = i.dc_anchor_id AND h.dimension = 'ppsd' "
            "AND (h.ppsd_sub = i.ppsd_sub OR (h.ppsd_sub IS NULL AND i.ppsd_sub IS NULL)) "
            "WHERE i.dimension = 'ppsd' AND i.current_level IS NULL AND h.changed_by = 'migration m094' "
            "AND h.previous_value IN ('leading', 'on_par', 'basic', 'absent')"
        )).fetchall()
        for ind_id, level in rows:
            conn.execute(text("UPDATE dc_state_indicators SET current_level = :l WHERE id = :id"),
                         {"l": level, "id": ind_id})
        if rows:
            done.append(f"{len(rows)} PPSD indicator(s): current level restored from the journal")
    return {"migration": MIGRATION_ID, "done": done}


upgrade = run
