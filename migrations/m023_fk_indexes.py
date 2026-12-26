from sqlalchemy import inspect as _sa_inspect
"""
m023 — Add indexes on all foreign-key columns.

SQLAlchemy index=True in the model definition only affects CREATE TABLE.
Existing databases need explicit CREATE INDEX statements.

All statements use IF NOT EXISTS — fully idempotent.
"""

from sqlalchemy import text
from sqlalchemy.engine import Engine


# (table, column) pairs that need an index
_INDEXES = [
    # ProjectNode
    ("project_nodes", "project_id"),
    ("project_nodes", "parent_id"),
    ("project_nodes", "import_batch_id"),
    # NodeHistory
    ("node_history", "node_id"),
    ("node_history", "project_id"),
    # DOMActivation
    ("dom_activations", "project_id"),
    ("dom_activations", "dom_node_id"),
    # ProjectEdge
    ("project_edges", "project_id"),
    ("project_edges", "pending_proposal_id"),
    # AuditLog
    ("audit_log", "user_id"),
    ("audit_log", "project_id"),
    ("audit_log", "proposal_id"),
    # ProjectDocument
    ("project_documents", "project_id"),
    ("project_documents", "uploaded_by"),
    # DocumentPassage
    ("document_passages", "document_id"),
    # EvidenceLink
    ("evidence_links", "passage_id"),
    ("evidence_links", "analysis_run_id"),
    # AnalysisRun
    ("analysis_runs", "project_id"),
    ("analysis_runs", "launched_by"),
    # ScoreProposal
    ("score_proposals", "analysis_run_id"),
    ("score_proposals", "project_id"),
    # ProposalReview (no project_id column on this table)
    ("proposal_reviews", "proposal_id"),
    ("proposal_reviews", "reviewer_id"),
    # NodeProposal
    ("node_proposals", "analysis_run_id"),
    ("node_proposals", "project_id"),
    ("node_proposals", "source_passage_id"),
    # Signal
    ("signals", "analysis_run_id"),
    ("signals", "project_id"),
    ("signals", "source_passage_id"),
    # GlossaryTerm
    ("glossary_terms", "owner_id"),
    # GlossaryRelation
    ("glossary_relations", "source_term_id"),
    ("glossary_relations", "target_term_id"),
    # TermMention
    ("term_mentions", "term_id"),
    ("term_mentions", "passage_id"),
    # GlossaryHistory
    ("glossary_history", "term_id"),
    ("glossary_history", "changed_by"),
    # ProjectMember
    ("project_members", "granted_by"),
]


def run(engine: Engine) -> str:
    created = []
    skipped = []

    with engine.connect() as conn:
        # Get existing tables
        existing_tables = set(_sa_inspect(conn).get_table_names())

        for table, column in _INDEXES:
            if table not in existing_tables:
                skipped.append(f"{table}.{column} (table absent)")
                continue

            # Check column exists before creating index — SQLite raises
            # OperationalError if the column is missing even with IF NOT EXISTS
            columns_in_table = {c["name"] for c in _sa_inspect(conn).get_columns(table)}
            if column not in columns_in_table:
                skipped.append(f"{table}.{column} (column absent)")
                continue

            idx_name = f"ix_{table}_{column}"
            conn.execute(text(
                f"CREATE INDEX IF NOT EXISTS {idx_name} ON {table}({column})"
            ))
            created.append(idx_name)

        conn.commit()

    return f"{len(created)} indexes created, {len(skipped)} skipped"
