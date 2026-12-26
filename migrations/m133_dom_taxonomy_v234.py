"""
m133_dom_taxonomy_v234.py
=========================
DOM ontology v2.3.4: one text for the specifications of MANAGE.L2.1.L3.4, MANAGE.L2.1.L3.5 and MANAGE.L2.2.L3.1, which
were each written twice, and unrealistic, contradictory or wrongly attributed figures corrected in the specifications.
No capability, relation or KPI added or removed.

An existing database is refreshed from the OWL file exactly as in m131: labels, definitions and 15-section content.
Kept separate because a database may already have recorded m132 with the v2.3.3 content. Idempotent.
"""
MIGRATION_ID = "m133_dom_taxonomy_v234"
DEPENDS_ON = ["m132_dom_taxonomy_v233"]


def run(engine) -> dict:
    from migrations import m131_dom_taxonomy_v232

    return {**m131_dom_taxonomy_v232.run(engine), "migration": MIGRATION_ID}


upgrade = run
