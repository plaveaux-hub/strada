from migrations._dialect import column_exists as _column_exists
"""
m004 — Score bridge.

Adds pending_proposal_id + score_source to project_edges.
Adds applied_at/applied_by/application_action to score_proposals.
Adds score audit columns to audit_log.
"""

from sqlalchemy import text





def run(engine):
    added = []

    with engine.connect() as conn:
        # project_edges
        for col, typedef in [
            ("pending_proposal_id", "INTEGER REFERENCES score_proposals(id)"),
            ("score_source", "VARCHAR(20)"),
        ]:
            if not _column_exists(conn, "project_edges", col):
                conn.execute(text(
                    f"ALTER TABLE project_edges ADD COLUMN {col} {typedef}"
                ))
                added.append(f"project_edges.{col}")

        # score_proposals
        for col, typedef in [
            ("applied_at", "TIMESTAMP"),
            ("applied_by", "VARCHAR(100)"),
            ("application_action", "VARCHAR(20)"),
        ]:
            if not _column_exists(conn, "score_proposals", col):
                conn.execute(text(
                    f"ALTER TABLE score_proposals ADD COLUMN {col} {typedef}"
                ))
                added.append(f"score_proposals.{col}")

        # audit_log
        for col, typedef in [
            ("score_before", "INTEGER"),
            ("score_after", "INTEGER"),
            ("source_before", "VARCHAR(20)"),
            ("source_after", "VARCHAR(20)"),
            ("proposal_id", "INTEGER"),
            ("rollback_available", "BOOLEAN DEFAULT 0"),
            ("rolled_back_by", "INTEGER"),
        ]:
            if not _column_exists(conn, "audit_log", col):
                conn.execute(text(
                    f"ALTER TABLE audit_log ADD COLUMN {col} {typedef}"
                ))
                added.append(f"audit_log.{col}")

        conn.commit()

    return f"{len(added)} columns added" if added else "already up to date"
