"""
m127_reference_proposals.py
===========================
`reference_proposals` (V75-8, SPEC-reference-relation-proposals §6): proposals to the author of the DOM model to
change its reference relations, default prerequisites (C-07) and readiness profiles (C-08). Idempotent.
"""
from migrations._dialect import table_exists

MIGRATION_ID = "m127_reference_proposals"
DEPENDS_ON = ["m126_run_manifests_and_replays"]


def run(engine) -> dict:
    from core.models import ReferenceProposal
    with engine.begin() as conn:
        if table_exists(conn, ReferenceProposal.__tablename__):
            return {"migration": MIGRATION_ID, "done": []}
        ReferenceProposal.__table__.create(conn, checkfirst=True)
    return {"migration": MIGRATION_ID, "done": [ReferenceProposal.__tablename__]}


upgrade = run
