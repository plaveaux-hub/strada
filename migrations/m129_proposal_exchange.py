"""
m129_proposal_exchange.py
=========================
The exchange around a proposal to the DOM model (V75-8 steps 1 and 2): sharing, submission and CDO validation columns
on `reference_proposals`; `proposal_opinions` (one per project) and `proposal_messages` (notes and messages). Idempotent.
"""
from migrations._dialect import add_column, table_exists

MIGRATION_ID = "m129_proposal_exchange"
DEPENDS_ON = ["m128_native_holders"]
COLUMNS = (("shared_at", "TIMESTAMP"), ("shared_by", "INTEGER REFERENCES users(id)"),
           ("submitted_at", "TIMESTAMP"), ("submitted_by", "INTEGER REFERENCES users(id)"),
           ("cdo_decision", "VARCHAR(20)"), ("cdo_at", "TIMESTAMP"), ("cdo_by", "INTEGER REFERENCES users(id)"),
           ("cdo_note", "TEXT"))


def run(engine) -> dict:
    from core.models import ProposalMessage, ProposalOpinion
    done = []
    with engine.begin() as conn:
        for name, ddl in COLUMNS:
            if add_column(conn, "reference_proposals", name, ddl):
                done.append(f"reference_proposals.{name}")
        for model in (ProposalOpinion, ProposalMessage):
            if not table_exists(conn, model.__tablename__):
                model.__table__.create(conn, checkfirst=True)
                done.append(model.__tablename__)
    return {"migration": MIGRATION_ID, "done": done}


upgrade = run
