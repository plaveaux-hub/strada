"""
m106_dom_taxonomy_v22.py
========================
DOM taxonomy v2.2.0: 15 AI L3 capabilities added (GOVERN.L2.1.L3.4-5, GOVERN.L2.2.L3.6-9,
MANAGE.L2.2.L3.7-8, MANAGE.L2.4.L3.6-7, MANAGE.L2.5.L3.5, BUILD.L2.3.L3.5-6, RUN.L2.3.L3.7-8),
16 L3 extended for AI, RUN.L2.2.L3.3 re-centred, RUN.L2.3 specifications carried into the OWL.

On an existing database:
  1. load_taxonomy_incremental() adds the new DOM nodes and refreshes labels and definitions
     (never deletes; nothing in the OWL was removed);
  2. the 15-section content is rebuilt from the OWL (dom_sections / dom_section_items only —
     no other table references them), so new and extended sections become visible.

A fresh database is loaded in full at start-up from the same OWL file: nothing to do.
Idempotent: running it again produces the same nodes and sections.
"""
import logging
import os

from sqlalchemy import text

from migrations._dialect import table_exists

MIGRATION_ID = "m106_dom_taxonomy_v22"
DEPENDS_ON = ["m105_dc_relations"]
log = logging.getLogger("strada.migrations")


def run(engine) -> dict:
    from migrations.m055_dom_taxonomy_v21 import _find_owl

    owl_path = _find_owl(engine)
    if not owl_path:
        return {"migration": MIGRATION_ID, "skipped": "OWL file not found"}

    with engine.connect() as conn:
        if not table_exists(conn, "dom_nodes") or not table_exists(conn, "dom_sections"):
            return {"migration": MIGRATION_ID, "skipped": "taxonomy tables absent"}
        if not conn.execute(text("SELECT COUNT(*) FROM dom_nodes")).scalar():
            return {"migration": MIGRATION_ID, "skipped": "empty taxonomy (loaded at start-up)"}

    from rdflib import Graph
    from sqlalchemy.orm import Session

    import core.taxonomy as taxonomy
    from core.models.dom import DOMSection, DOMSectionItem

    with Session(engine) as session:
        result = taxonomy.load_taxonomy_incremental(session, owl_path)
        session.commit()

        g = Graph()
        g.parse(owl_path, format="xml")
        session.query(DOMSectionItem).delete(synchronize_session=False)
        session.query(DOMSection).delete(synchronize_session=False)
        session.flush()
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(owl_path)))
        items = taxonomy._load_sections(g, session, base_dir)
        session.commit()

    summary = {"migration": MIGRATION_ID, "added": result.get("added", 0),
               "updated": result.get("updated", 0), "section_items": items}
    log.info("m106: %s", summary)
    return summary


upgrade = run
