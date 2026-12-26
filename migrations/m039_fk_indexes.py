"""
m039_fk_indexes — FK column indexes for performance (ISO 25010 P7)

Adds index=True-equivalent CREATE INDEX statements for 64 FK columns
that were missing indexes. Prioritised by query frequency:

  High priority (SDRI, CollectionRun, Signal chains):
    baseline_run_id, supersedes_signal_id, canonical_signal_id,
    glossary_term_id, dom_node_id (DOMActivation)

  Medium priority (project-scoped queries):
    project_id on ImportBatch, ProjectEdge, DCMapping, OrgUnit,
    OrgUnitRelation, OrgUnitDCLink, ProjectGlossaryDomain,
    GlossaryComment, GlossaryNotification, GlossaryImportBatch

  Standard FK (created_by, updated_by, reviewed_by audit columns):
    All remaining created_by / updated_by / validated_by / resolved_by

Non-destructive: CREATE INDEX IF NOT EXISTS on all indexes.
Safe to run on existing databases with data.
"""

from sqlalchemy import text
from sqlalchemy.engine import Engine


def run(engine: Engine) -> str:
    indexes = [
        # ── High priority — query hot paths ───────────────────────────────────
        ("ix_dom_nodes_parent_id",              "dom_nodes",              "parent_id"),
        ("ix_dom_section_items_section_id",     "dom_section_items",      "section_id"),
        ("ix_projects_owner_id",                "projects",               "owner_id"),
        ("ix_collection_runs_baseline_run_id",  "collection_runs",        "baseline_run_id"),
        ("ix_collection_runs_created_by",       "collection_runs",        "created_by"),
        ("ix_import_batches_project_id",        "import_batches",         "project_id"),
        ("ix_import_batches_user_id",           "import_batches",         "user_id"),
        ("ix_dom_activations_dom_node_id",      "dom_activations",        "dom_node_id"),
        ("ix_project_edges_project_id",         "project_edges",          "project_id"),
        ("ix_signals_canonical_signal_id",      "signals",                "canonical_signal_id"),
        ("ix_signals_glossary_term_id",         "signals",                "glossary_term_id"),
        ("ix_signals_supersedes_signal_id",     "signals",                "supersedes_signal_id"),
        ("ix_future_projections_baseline_run",  "future_projections",     "baseline_run_id"),
        ("ix_future_projections_analyst_id",    "future_projections",     "analyst_id"),

        # ── Medium priority — project-scoped ──────────────────────────────────
        ("ix_project_glossary_domains_proj",    "project_glossary_domains", "project_id"),
        ("ix_project_glossary_domains_by",      "project_glossary_domains", "activated_by"),
        ("ix_glossary_definitions_term_id",     "glossary_definitions",   "term_id"),
        ("ix_glossary_definitions_updated_by",  "glossary_definitions",   "updated_by"),
        ("ix_glossary_relations_created_by",    "glossary_relations",     "created_by"),
        ("ix_glossary_comments_term_id",        "glossary_comments",      "term_id"),
        ("ix_glossary_comments_author_id",      "glossary_comments",      "author_id"),
        ("ix_glossary_comments_parent_id",      "glossary_comments",      "parent_comment_id"),
        ("ix_glossary_comments_resolved_by",    "glossary_comments",      "resolved_by"),
        ("ix_glossary_notifications_user_id",   "glossary_notifications",  "user_id"),
        ("ix_glossary_notifications_term_id",   "glossary_notifications",  "term_id"),
        ("ix_glossary_import_batches_user_id",  "glossary_import_batches", "user_id"),
        ("ix_skos_mappings_validated_by",       "skos_inter_mappings",    "validated_by"),
        ("ix_glossary_history_parent_id",       "glossary_history",       "parent_history_id"),
        ("ix_stakeholders_org_unit_id",         "stakeholders",           "org_unit_id"),
        ("ix_stakeholders_created_by",          "stakeholders",           "created_by"),
        ("ix_citizenship_raci_stakeholder_id",  "citizenship_raci",       "stakeholder_id"),
        ("ix_citizenship_raci_dc_node_id",      "citizenship_raci",       "dc_node_id"),
        ("ix_dc_mappings_project_id",           "dc_mappings",            "project_id"),
        ("ix_dc_mappings_project_node_id",      "dc_mappings",            "project_node_id"),
        ("ix_dc_mappings_dom_dc_id",            "dc_mappings",            "dom_dc_id"),
        ("ix_dc_mappings_created_by",           "dc_mappings",            "created_by"),
        ("ix_dc_dom_edges_source_dc_id",        "dc_dom_edges",           "source_dc_id"),
        ("ix_dc_dom_edges_target_dc_id",        "dc_dom_edges",           "target_dc_id"),
        ("ix_org_units_project_id",             "org_units",              "project_id"),
        ("ix_org_units_parent_id",              "org_units",              "parent_id"),
        ("ix_org_units_created_by",             "org_units",              "created_by"),
        ("ix_org_unit_relations_project_id",    "org_unit_relations",     "project_id"),
        ("ix_org_unit_relations_source_ou",     "org_unit_relations",     "source_ou_id"),
        ("ix_org_unit_relations_target_ou",     "org_unit_relations",     "target_ou_id"),
        ("ix_org_unit_relations_child_ou",      "org_unit_relations",     "child_ou_id"),
        ("ix_org_unit_relations_parent_ou",     "org_unit_relations",     "parent_ou_id"),
        ("ix_org_unit_relations_signal_id",     "org_unit_relations",     "signal_id"),
        ("ix_org_unit_dc_links_project_id",     "org_unit_dc_links",      "project_id"),
        ("ix_org_unit_dc_links_org_unit_id",    "org_unit_dc_links",      "org_unit_id"),
        ("ix_org_unit_dc_links_dom_dc_id",      "org_unit_dc_links",      "dom_dc_id"),
        ("ix_org_unit_dc_links_dc_mapping_id",  "org_unit_dc_links",      "dc_mapping_id"),
        ("ix_dc_state_indicators_updated_by",   "dc_state_indicators",    "updated_by"),
        ("ix_dc_accountability_assigned_by",    "dc_accountability",      "assigned_by"),

        # ── Audit / secondary ─────────────────────────────────────────────────
        ("ix_audit_log_rolled_back_by",         "audit_log",              "rolled_back_by"),
        ("ix_evidence_links_created_by",        "evidence_links",         "created_by"),
        ("ix_signal_revisions_revised_by",      "signal_revisions",       "revised_by"),
        ("ix_member_scopes_granted_by",         "project_member_scopes",  "granted_by"),
        ("ix_pending_indicator_reviewed_by",    "pending_indicator_updates", "reviewed_by"),
        ("ix_pending_indicator_applied_id",     "pending_indicator_updates", "applied_indicator_id"),
        ("ix_glossary_terms_validator_id",      "glossary_terms",         "validator_id"),
        ("ix_glossary_terms_principal_term_id", "glossary_terms",         "principal_term_id"),
        ("ix_glossary_terms_created_by",        "glossary_terms",         "created_by"),
    ]

    created = 0
    skipped = 0
    errors = []

    with engine.connect() as conn:
        # Get list of tables that actually exist
        from migrations._dialect import table_names
        existing_tables = table_names(conn)

        for idx_name, table, column in indexes:
            if table not in existing_tables:
                skipped += 1
                continue
            try:
                with conn.begin_nested():       # a failure (missing column) must not abort the rest on PostgreSQL
                    conn.execute(text(
                        f"CREATE INDEX IF NOT EXISTS {idx_name} ON {table} ({column})"
                    ))
                created += 1
            except Exception as e:
                errors.append(f"{idx_name}: {e}")

        conn.commit()

    summary = f"m039: {created} indexes created, {skipped} tables skipped"
    if errors:
        summary += f", {len(errors)} errors: {errors[:3]}"
    return summary
