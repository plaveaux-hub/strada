"""
m131_dom_taxonomy_v232.py
=========================
DOM ontology v2.3.2: consistency release, no capability added, removed or renamed. Production operation belongs
to RUN.L2.3 (BUILD designs, builds, delivers, evolves); L1 and L2 texts cite the AI capabilities; governance
is attributed to GOVERN; stakeholders AI System Owner and Data Steward.

On an existing database:
  1. load_taxonomy_incremental() refreshes labels and definitions (never deletes);
  2. the 15-section content is rebuilt from the OWL (dom_sections / dom_section_items only — no other table
     references them), in one transaction: a failure leaves the former content in place.
The typed relations follow the OWL at every start-up (sync_taxonomy_from_owl).

A fresh database is loaded in full at start-up from the same OWL file: nothing to do. Idempotent.
"""
import logging
import os

from sqlalchemy import text

from migrations._dialect import table_exists

MIGRATION_ID = "m131_dom_taxonomy_v232"
DEPENDS_ON = ["m130_domdl_evaluation"]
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

    graph = Graph()
    graph.parse(owl_path, format="xml")
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(owl_path)))

    with Session(engine) as session:
        result = taxonomy.load_taxonomy_incremental(session, owl_path)
        session.commit()
        session.query(DOMSectionItem).delete(synchronize_session=False)
        session.query(DOMSection).delete(synchronize_session=False)
        session.flush()
        items = taxonomy._load_sections(graph, session, base_dir)
        session.commit()

    summary = {"migration": MIGRATION_ID, "added": result.get("added", 0),
               "updated": result.get("updated", 0), "section_items": items}
    log.info("m131: %s", summary)
    return summary


upgrade = run
