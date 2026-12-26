"""
m118_signal_dc_anchor_repair.py
===============================
Signals whose `dc_anchor_id` is not a DOM capability (a project node id returned by the model) get the first
DOM capability among their candidates, or no anchor. Tensions keyed to such a value follow their signals when
both now share a capability; otherwise they are superseded with a note (they compared signals on a key that was
not a capability). 30 November 2026.

Idempotent: once repaired, no signal or tension carries an unknown anchor. Skipped while the taxonomy is not loaded.
"""
from sqlalchemy import text

from migrations._dialect import table_exists

MIGRATION_ID = "m118_signal_dc_anchor_repair"
DEPENDS_ON = ["m117_increment_estimates"]

NOTE = "Superseded: the signals were compared on an anchor that is not a DOM capability (repaired 30 Nov 2026)."


def run(engine) -> dict:
    from core.dc_anchor import resolve
    out = {"migration": MIGRATION_ID, "signals": 0, "tensions_moved": 0, "tensions_superseded": 0}
    with engine.begin() as conn:
        if not (table_exists(conn, "signals") and table_exists(conn, "dom_nodes")):
            return out
        if not conn.execute(text("SELECT 1 FROM dom_nodes")).first():
            return out
        rows = conn.execute(text(
            "SELECT id, dc_anchor_id, dc_candidates FROM signals WHERE dc_anchor_id IS NOT NULL "
            "AND dc_anchor_id NOT IN (SELECT id FROM dom_nodes)")).fetchall()
        anchor = {}
        for sid, value, cands in rows:
            fixed = resolve(conn, value, cands)
            conn.execute(text("UPDATE signals SET dc_anchor_id = :a WHERE id = :i"), {"a": fixed, "i": sid})
            anchor[sid] = fixed
            out["signals"] += 1
        if not table_exists(conn, "signal_tensions"):
            return out
        bad = conn.execute(text(
            "SELECT t.id, t.signal_a_id, t.signal_b_id, sa.dc_anchor_id, sb.dc_anchor_id FROM signal_tensions t "
            "JOIN signals sa ON sa.id = t.signal_a_id LEFT JOIN signals sb ON sb.id = t.signal_b_id "
            "WHERE t.dc_anchor_id NOT IN (SELECT id FROM dom_nodes)")).fetchall()
        for tid, _a, b, anchor_a, anchor_b in bad:
            if anchor_a and (b is None or anchor_a == anchor_b):
                conn.execute(text("UPDATE signal_tensions SET dc_anchor_id = :a WHERE id = :i"), {"a": anchor_a, "i": tid})
                out["tensions_moved"] += 1
            else:
                res = conn.execute(text(
                    "UPDATE signal_tensions SET status = 'superseded', resolution_note = :n WHERE id = :i "
                    "AND status <> 'superseded'"), {"n": NOTE, "i": tid})
                out["tensions_superseded"] += res.rowcount or 0
    return out


upgrade = run
