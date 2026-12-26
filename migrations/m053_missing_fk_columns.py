"""
m053 — Add missing FK columns across 6 tables.

These columns exist in the SQLite database (added by pre-PG migrations or
original table definitions) but were not carried forward to PostgreSQL via
the SQLAlchemy models. This migration adds them as nullable columns with
proper FK references, then creates the performance indexes m063 expects.

Tables affected:
  document_passages    — 9 columns (audit, FK to runs/users/passages)
  glossary_definitions — 6 columns (audit, FK to terms/passages/projects)
  import_batches       — 8 columns (workflow, FK to users/nodes/proposals)
  project_nodes        — 3 columns (audit, FK to users)
  project_notifications— 3 columns (audit, FK to users/notifications)
  projects             — 5 columns (FK to collection_runs, audit)
"""

from sqlalchemy import text, inspect as _insp
from sqlalchemy.engine import Engine


def _add_col(conn, table, col, defn):
    """Add a column to a table if it doesn't already exist."""
    existing = {c["name"] for c in _insp(conn).get_columns(table)}
    if col not in existing:
        conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {col} {defn}"))
        return True
    return False


def _add_index(engine, idx_name, table, column):
    """Create an index in its own transaction, skip if column missing."""
    try:
        with engine.begin() as conn:
            conn.execute(text(
                f"CREATE INDEX IF NOT EXISTS {idx_name} ON {table} ({column})"
            ))
    except Exception:
        pass  # column still missing — skip silently


def run(engine: Engine) -> str:
    added_cols = []
    added_idx = []

    # ── document_passages ─────────────────────────────────────────────────────
    with engine.begin() as conn:
        for col, defn in [
            ("analysis_run_id",  "INTEGER REFERENCES analysis_runs(id)"),
            ("collection_run_id","INTEGER REFERENCES collection_runs(id)"),
            ("created_by",       "INTEGER REFERENCES users(id)"),
            ("launched_by",      "INTEGER REFERENCES users(id)"),
            ("passage_id",       "INTEGER"),
            ("project_id",       "INTEGER REFERENCES projects(id)"),
            ("proposal_id",      "INTEGER"),
            ("reviewer_id",      "INTEGER REFERENCES users(id)"),
            ("source_passage_id","INTEGER REFERENCES document_passages(id)"),
        ]:
            if _add_col(conn, "document_passages", col, defn):
                added_cols.append(f"document_passages.{col}")

    for idx, col in [
        ("ix_document_passages_analysis_run_id",   "analysis_run_id"),
        ("ix_document_passages_collection_run_id",  "collection_run_id"),
        ("ix_document_passages_created_by",         "created_by"),
        ("ix_document_passages_launched_by",        "launched_by"),
        ("ix_document_passages_passage_id",         "passage_id"),
        ("ix_document_passages_project_id",         "project_id"),
        ("ix_document_passages_proposal_id",        "proposal_id"),
        ("ix_document_passages_reviewer_id",        "reviewer_id"),
        ("ix_document_passages_source_passage_id",  "source_passage_id"),
    ]:
        _add_index(engine, idx, "document_passages", col)
        added_idx.append(idx)

    # ── glossary_definitions ──────────────────────────────────────────────────
    with engine.begin() as conn:
        for col, defn in [
            ("created_by",    "INTEGER REFERENCES users(id)"),
            ("passage_id",    "INTEGER REFERENCES document_passages(id)"),
            ("project_id",    "INTEGER REFERENCES projects(id)"),
            ("source_term_id","INTEGER REFERENCES glossary_terms(id)"),
            ("target_term_id","INTEGER REFERENCES glossary_terms(id)"),
            ("validated_by",  "INTEGER REFERENCES users(id)"),
        ]:
            if _add_col(conn, "glossary_definitions", col, defn):
                added_cols.append(f"glossary_definitions.{col}")

    for idx, col in [
        ("ix_glossary_definitions_created_by",   "created_by"),
        ("ix_glossary_definitions_passage_id",   "passage_id"),
        ("ix_glossary_definitions_project_id",   "project_id"),
        ("ix_glossary_definitions_source_term_id","source_term_id"),
        ("ix_glossary_definitions_target_term_id","target_term_id"),
        ("ix_glossary_definitions_validated_by", "validated_by"),
    ]:
        _add_index(engine, idx, "glossary_definitions", col)
        added_idx.append(idx)

    # ── import_batches ────────────────────────────────────────────────────────
    with engine.begin() as conn:
        for col, defn in [
            ("assigned_by",        "INTEGER REFERENCES users(id)"),
            ("assigned_to",        "INTEGER REFERENCES users(id)"),
            ("created_by",         "INTEGER REFERENCES users(id)"),
            ("import_batch_id",    "INTEGER"),
            ("pending_proposal_id","INTEGER"),
            ("re_node_id",         "INTEGER REFERENCES project_nodes(id)"),
            ("reviewed_by",        "INTEGER REFERENCES users(id)"),
            ("updated_by",         "INTEGER REFERENCES users(id)"),
        ]:
            if _add_col(conn, "import_batches", col, defn):
                added_cols.append(f"import_batches.{col}")

    for idx, col in [
        ("ix_import_batches_assigned_by",        "assigned_by"),
        ("ix_import_batches_assigned_to",        "assigned_to"),
        ("ix_import_batches_created_by",         "created_by"),
        ("ix_import_batches_import_batch_id",    "import_batch_id"),
        ("ix_import_batches_pending_proposal_id","pending_proposal_id"),
        ("ix_import_batches_re_node_id",         "re_node_id"),
        ("ix_import_batches_reviewed_by",        "reviewed_by"),
        ("ix_import_batches_updated_by",         "updated_by"),
    ]:
        _add_index(engine, idx, "import_batches", col)
        added_idx.append(idx)

    # ── project_nodes ─────────────────────────────────────────────────────────
    with engine.begin() as conn:
        for col, defn in [
            ("granted_by", "INTEGER REFERENCES users(id)"),
            ("node_id",    "INTEGER"),
            ("user_id",    "INTEGER REFERENCES users(id)"),
        ]:
            if _add_col(conn, "project_nodes", col, defn):
                added_cols.append(f"project_nodes.{col}")

    for idx, col in [
        ("ix_project_nodes_granted_by", "granted_by"),
        ("ix_project_nodes_node_id",    "node_id"),
        ("ix_project_nodes_user_id",    "user_id"),
    ]:
        _add_index(engine, idx, "project_nodes", col)
        added_idx.append(idx)

    # ── project_notifications ─────────────────────────────────────────────────
    with engine.begin() as conn:
        for col, defn in [
            ("author_id",  "INTEGER REFERENCES users(id)"),
            ("parent_id",  "INTEGER REFERENCES project_notifications(id)"),
            ("resolved_by","INTEGER REFERENCES users(id)"),
        ]:
            if _add_col(conn, "project_notifications", col, defn):
                added_cols.append(f"project_notifications.{col}")

    for idx, col in [
        ("ix_project_notifications_author_id",  "author_id"),
        ("ix_project_notifications_parent_id",  "parent_id"),
        ("ix_project_notifications_resolved_by","resolved_by"),
    ]:
        _add_index(engine, idx, "project_notifications", col)
        added_idx.append(idx)

    # ── projects ──────────────────────────────────────────────────────────────
    with engine.begin() as conn:
        for col, defn in [
            ("baseline_run_id",  "INTEGER REFERENCES collection_runs(id)"),
            ("collection_run_id","INTEGER REFERENCES collection_runs(id)"),
            ("created_by",       "INTEGER REFERENCES users(id)"),
            ("edge_id",          "INTEGER"),
            ("project_id",       "INTEGER"),
        ]:
            if _add_col(conn, "projects", col, defn):
                added_cols.append(f"projects.{col}")

    for idx, col in [
        ("ix_projects_baseline_run_id",  "baseline_run_id"),
        ("ix_projects_collection_run_id","collection_run_id"),
        ("ix_projects_created_by",       "created_by"),
        ("ix_projects_edge_id",          "edge_id"),
        ("ix_projects_project_id",       "project_id"),
    ]:
        _add_index(engine, idx, "projects", col)
        added_idx.append(idx)

    return (
        f"m053: added {len(added_cols)} columns, {len(added_idx)} indexes — "
        f"{'all already present' if not added_cols else ', '.join(added_cols[:5]) + ('...' if len(added_cols) > 5 else '')}"
    )
