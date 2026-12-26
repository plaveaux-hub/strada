"""
m098_document_producer_and_hints.py
===================================
Documents: who produced them (author or organisational unit, and the unit it matches) and where
the proposed metadata came from (file properties, title, content).

Idempotent: columns are added only when missing.
"""
from migrations._dialect import add_column

MIGRATION_ID = "m098_document_producer_and_hints"
DEPENDS_ON = ["m097_signal_node_assessment"]


def run(engine) -> dict:
    done = []
    with engine.begin() as conn:
        for column, ddl in (("produced_by", "VARCHAR(200)"), ("produced_by_ou_id", "INTEGER"),
                            ("metadata_hints", "TEXT")):
            if add_column(conn, "project_documents", column, ddl):
                done.append(f"project_documents.{column}")
    return {"migration": MIGRATION_ID, "done": done}


upgrade = run
