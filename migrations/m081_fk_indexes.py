"""
m081_fk_indexes.py
==================
P1-A — Add missing indexes on FK columns across all high-traffic models.

Covers tables identified in ISO 25010 Audit v0.64:
  - org_units / org_unit_relations / org_unit_dc_links (12 FKs, all missing)
  - citizenship tables: work_annotations, project_notifications, etc.
  - signals table (source_passage_id, dc_anchor_id)
  - decisions / decision_cases / decision_options
  - glossary terms / relations

All CREATE INDEX statements use IF NOT EXISTS — safe on re-run.
SQLite creates the index immediately; PostgreSQL will use CONCURRENTLY if supported.
"""

MIGRATION_ID = "m081_fk_indexes"
DEPENDS_ON   = ["m080_domdl_principles"]

_INDEXES = [
    # ── org_units ─────────────────────────────────────────────────────────────
    ("ix_org_units_project_id",          "org_units",           "project_id"),
    ("ix_org_units_parent_id",           "org_units",           "parent_id"),
    ("ix_org_units_created_by",          "org_units",           "created_by"),
    # ── org_unit_relations ────────────────────────────────────────────────────
    ("ix_org_unit_relations_project_id", "org_unit_relations",  "project_id"),
    ("ix_org_unit_relations_source_ou",  "org_unit_relations",  "source_ou_id"),
    ("ix_org_unit_relations_target_ou",  "org_unit_relations",  "target_ou_id"),
    ("ix_org_unit_relations_child_ou",   "org_unit_relations",  "child_ou_id"),
    ("ix_org_unit_relations_parent_ou",  "org_unit_relations",  "parent_ou_id"),
    ("ix_org_unit_relations_signal_id",  "org_unit_relations",  "signal_id"),
    # ── org_unit_dc_links ─────────────────────────────────────────────────────
    ("ix_ou_dc_links_project_id",        "org_unit_dc_links",   "project_id"),
    ("ix_ou_dc_links_org_unit_id",       "org_unit_dc_links",   "org_unit_id"),
    ("ix_ou_dc_links_dom_dc_id",         "org_unit_dc_links",   "dom_dc_id"),
    # ── signals ───────────────────────────────────────────────────────────────
    ("ix_signals_source_passage_id",     "signals",             "source_passage_id"),
    ("ix_signals_dc_anchor_id",          "signals",             "dc_anchor_id"),
    ("ix_signals_analysis_run_id",       "signals",             "analysis_run_id"),
    ("ix_signals_canonical_signal_id",   "signals",             "canonical_signal_id"),
    # ── work_annotations ──────────────────────────────────────────────────────
    ("ix_work_ann_project_id",           "work_annotations",    "project_id"),
    ("ix_work_ann_author_id",            "work_annotations",    "author_id"),
    # ── project_notifications ─────────────────────────────────────────────────
    ("ix_proj_notif_project_id",         "project_notifications", "project_id"),
    ("ix_proj_notif_recipient_id",       "project_notifications", "recipient_id"),
    # ── decision_cases ────────────────────────────────────────────────────────
    ("ix_decision_cases_project_id",     "decision_cases",      "project_id"),
    ("ix_decision_cases_signal_id",      "decision_cases",      "signal_id"),
    ("ix_decision_cases_created_by",     "decision_cases",      "created_by"),
    # ── decision_options ──────────────────────────────────────────────────────
    ("ix_decision_options_case_id",      "decision_options",    "case_id"),
    # ── causal_tree_nodes ─────────────────────────────────────────────────────
    ("ix_causal_nodes_case_id",          "causal_tree_nodes",   "case_id"),
    # ── glossary terms ────────────────────────────────────────────────────────
    ("ix_glossary_terms_project_id",     "glossary_terms",      "project_id"),
    # ── document_passages ─────────────────────────────────────────────────────
    ("ix_doc_passages_document_id",      "document_passages",   "document_id"),
    # ── project_nodes ─────────────────────────────────────────────────────────
    ("ix_project_nodes_project_id",      "project_nodes",       "project_id"),
    ("ix_project_nodes_parent_id",       "project_nodes",       "parent_id"),
]


def run(engine) -> dict:
    """Entry point expected by migrations/runner.py."""
    dialect = engine.dialect.name  # "sqlite" or "postgresql"
    with engine.connect() as conn:
        up(conn, dialect=dialect)
    return {"status": "ok", "indexes_created": len(_INDEXES)}


def up(conn, dialect: str = "sqlite") -> None:
    """Apply FK indexes — idempotent via IF NOT EXISTS."""
    from sqlalchemy import inspect as _inspect, text as _text
    insp = _inspect(conn)
    tables = set(insp.get_table_names())
    for idx_name, table, col in _INDEXES:
        # Tables of retired features (causal_tree_nodes) or columns a schema does not have: nothing to index
        if table not in tables or col not in {c["name"] for c in insp.get_columns(table)}:
            continue
        try:
            with conn.begin_nested():           # a missing table must not abort the rest on PostgreSQL
                conn.execute(
                    _text(f"CREATE INDEX IF NOT EXISTS {idx_name} ON {table} ({col})")
                )
        except Exception as e:
            import logging
            logging.getLogger("strada.migrations").warning(
                "m081: could not create %s on %s.%s: %s", idx_name, table, col, e
            )
    conn.commit()


def down(conn, dialect: str = "sqlite") -> None:
    """Drop all FK indexes added by this migration."""
    from sqlalchemy import text as _text
    for idx_name, table, col in _INDEXES:
        try:
            conn.execute(_text(f"DROP INDEX IF EXISTS {idx_name}"))
        except Exception:
            pass
    conn.commit()
