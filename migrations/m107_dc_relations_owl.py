"""
m107_dc_relations_owl.py
========================
DC-DC relations from the DOM OWL v2.3 (typed dom:DCRelation, dom:EnablerContribution).

1. dc_relation_refinements gets status / origin / excerpt: AI extraction and drift learning now
   only propose project relations, which an analyst accepts or rejects.
2. The taxonomy layer (validated DCDOMEdge rows) is loaded from the OWL (source_section OWL / OWL-EC).
3. Relations created before v2.3 for the whole installation (AI extraction, manual, drift) are not
   reference knowledge: each is copied into every project as a project relation — accepted if it was
   validated, proposed if it was proposed — then marked superseded. Nothing is deleted.

Idempotent.
"""
import logging

from sqlalchemy import inspect, text

from migrations._dialect import table_exists

MIGRATION_ID = "m107_dc_relations_owl"
DEPENDS_ON = ["m105_dc_relations", "m106_dom_taxonomy_v22"]
log = logging.getLogger("strada.migrations")


def run(engine) -> dict:
    done = []
    with engine.begin() as conn:
        if not table_exists(conn, "dc_relation_refinements"):
            return {"migration": MIGRATION_ID, "done": ["skipped: no relation table"]}
        cols = {c["name"] for c in inspect(conn).get_columns("dc_relation_refinements")}
        for name, ddl in (("status", "VARCHAR(20) NOT NULL DEFAULT 'accepted'"),
                          ("origin", "VARCHAR(20) NOT NULL DEFAULT 'manual'"),
                          ("excerpt", "TEXT")):
            if name not in cols:
                conn.execute(text(f"ALTER TABLE dc_relation_refinements ADD COLUMN {name} {ddl}"))
                done.append(f"dc_relation_refinements.{name}")
        if not table_exists(conn, "dom_nodes") or not conn.execute(text("SELECT COUNT(*) FROM dom_nodes")).scalar():
            return {"migration": MIGRATION_ID, "done": done + ["taxonomy not loaded yet: sync at startup"]}

    from sqlalchemy.orm import Session
    from core.models import DCDOMEdge, DCRelationRefinement, Project
    from packages.readiness.services import relations_service as rs

    from core.taxonomy_prerequisites import default_dc_relations, default_enabler_contributions
    owl_keys = {(r["source"], r["target"], r["type"]) for r in default_dc_relations()}
    owl_keys |= {(c["source"], c["target"], "enabled_by") for c in default_enabler_contributions()}

    with Session(engine) as db:
        legacy = (db.query(DCDOMEdge)
                  .filter(~DCDOMEdge.source_section.in_(rs.OWL_SECTIONS) | DCDOMEdge.source_section.is_(None),
                          DCDOMEdge.status.in_(("validated", "proposed")))
                  .all())
        projects = [p.id for p in db.query(Project.id).all()]
        copied = 0
        for e in legacy:
            if (e.source_dc_id, e.target_dc_id, e.relation_type or "depends_on") in owl_keys:
                continue                          # the OWL states it: the sync below adopts the row
            for pid in projects:
                exists = db.query(DCRelationRefinement).filter_by(
                    project_id=pid, source_dc_id=e.source_dc_id, target_dc_id=e.target_dc_id,
                    relation_type=e.relation_type or "depends_on").first()
                if exists is not None:
                    continue
                db.add(DCRelationRefinement(
                    project_id=pid, source_dc_id=e.source_dc_id, target_dc_id=e.target_dc_id,
                    relation_type=e.relation_type or "depends_on", action="add",
                    weight=max(1, min(5, e.weight or 3)),
                    why=f"Installation-wide relation before DOM OWL v2.3 ({e.source_section or 'unknown'} source)"
                        + (f": {e.notes}" if e.notes else ""),
                    status="accepted" if e.status == "validated" else "proposed",
                    origin="migrated", excerpt=e.excerpt))
                copied += 1
            e.status = "superseded"
        db.flush()
        stats = rs.sync_taxonomy_from_owl(db)
        db.commit()
    done.append(f"{len(legacy)} pre-v2.3 relation(s) moved to the projects ({copied} project relations)")
    done.append(f"taxonomy layer from the OWL: {stats}")
    log.info("m107: %s", done)
    return {"migration": MIGRATION_ID, "done": done}


upgrade = run
