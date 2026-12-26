"""
m132_dom_taxonomy_v233.py
=========================
DOM ontology v2.3.3: section 5 (Relationship to Other Macro-Processes) written for the 11 GOVERN L3 sheets that only
named the macro-processes, and accents restored in the French labels. No capability added, removed or renamed.

An existing database is refreshed from the OWL file exactly as in m131: labels, definitions and 15-section content.
Kept separate because a database may already have recorded m131 with the v2.3.2 content. Idempotent.
"""
MIGRATION_ID = "m132_dom_taxonomy_v233"
DEPENDS_ON = ["m131_dom_taxonomy_v232"]


def run(engine) -> dict:
    from migrations import m131_dom_taxonomy_v232

    return {**m131_dom_taxonomy_v232.run(engine), "migration": MIGRATION_ID}


upgrade = run
