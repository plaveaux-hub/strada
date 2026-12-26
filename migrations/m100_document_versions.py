"""
m100_document_versions.py
=========================
A document can be the new version of an earlier one (decided 17 November 2026).

project_documents.supersedes_document_id  the earlier version this document replaces
signals.superseded_on                     the day a signal stopped being current: the date the
                                          newer version was written (history before it stands)
signals.superseded_by_document_id         the newer version that replaced it

Idempotent.
"""
from migrations._dialect import add_column, table_exists

MIGRATION_ID = "m100_document_versions"
DEPENDS_ON = ["m099_temporality"]


def run(engine) -> dict:
    done = []
    with engine.begin() as conn:
        if table_exists(conn, "project_documents") and add_column(
                conn, "project_documents", "supersedes_document_id",
                "INTEGER REFERENCES project_documents(id) ON DELETE SET NULL"):
            done.append("project_documents.supersedes_document_id")
        if table_exists(conn, "signals"):
            if add_column(conn, "signals", "superseded_on", "VARCHAR(20)"):
                done.append("signals.superseded_on")
            if add_column(conn, "signals", "superseded_by_document_id", "INTEGER"):
                done.append("signals.superseded_by_document_id")
    return {"migration": MIGRATION_ID, "done": done}


upgrade = run
