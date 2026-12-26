"""
m090_run_l2_3_sections.py
=========================
DOM v2.1 added RUN.L2.3 (DataOps & Platform Operations) and its six L3 capabilities.
Their 15-section specifications live in data/dom_sections.json; databases seeded before
they were written hold empty section rows for these nodes. This fills the missing items.
Never overwrites an existing item. Idempotent.
"""
import json
import logging
import os
import re

from sqlalchemy import text

from migrations._dialect import table_exists

MIGRATION_ID = "m090_run_l2_3_sections"
DEPENDS_ON = ["m089_re_followup"]
log = logging.getLogger("strada.migrations")

_NODE_IDS = ["RUN.L2.3"] + [f"RUN.L2.3.L3.{i}" for i in range(1, 7)]
_JSON = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "dom_sections.json")


def run(engine) -> dict:
    from core.taxonomy import SECTION_METADATA

    with open(_JSON, encoding="utf-8") as f:
        book = json.load(f)
    inserted = 0
    with engine.connect() as conn:
        if not (table_exists(conn, "dom_nodes") and table_exists(conn, "dom_sections")
                and table_exists(conn, "dom_section_items")):
            return {"skipped": "taxonomy tables not present"}
        for node_id in _NODE_IDS:
            if node_id not in book:
                continue
            if conn.execute(text("SELECT 1 FROM dom_nodes WHERE id = :n"), {"n": node_id}).fetchone() is None:
                continue  # taxonomy not seeded with this node: nothing to fill
            for num in range(1, 16):
                items = book[node_id].get(str(num), [])
                if not items:
                    continue
                row = conn.execute(
                    text("SELECT id FROM dom_sections WHERE dom_node_id = :n AND section_number = :s"),
                    {"n": node_id, "s": num},
                ).fetchone()
                if row is None:
                    meta = SECTION_METADATA[num]
                    conn.execute(
                        text("INSERT INTO dom_sections (dom_node_id, section_number, section_label, "
                             "section_category, primary_dimension) VALUES (:n, :s, :l, :c, :d)"),
                        {"n": node_id, "s": num, "l": meta["label"], "c": meta["category"], "d": meta["dimension"]},
                    )
                    row = conn.execute(
                        text("SELECT id FROM dom_sections WHERE dom_node_id = :n AND section_number = :s"),
                        {"n": node_id, "s": num},
                    ).fetchone()
                sid = row[0]
                if conn.execute(text("SELECT 1 FROM dom_section_items WHERE section_id = :i LIMIT 1"),
                                {"i": sid}).fetchone():
                    continue
                for order, item in enumerate(items, 1):
                    kpi = tool_cat = tool_ex = None
                    if num == 14:
                        m = re.search(r"\(target:\s*([^)]+)\)", item)
                        kpi = m.group(1).strip() if m else None
                    if num == 11:
                        m = re.match(r"^([^(]+)\(([^)]+)\)", item)
                        if m:
                            tool_cat, tool_ex = m.group(1).strip(), m.group(2).strip()
                    conn.execute(
                        text("INSERT INTO dom_section_items (section_id, item_order, item_text, "
                             "tool_category, tool_example, kpi_target) "
                             "VALUES (:sid, :o, :t, :tc, :te, :k)"),
                        {"sid": sid, "o": order, "t": item, "tc": tool_cat, "te": tool_ex, "k": kpi},
                    )
                    inserted += 1
        conn.commit()
    log.info("m090: %d RUN.L2.3 section items inserted", inserted)
    return {"inserted": inserted}
