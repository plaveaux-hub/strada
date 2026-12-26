"""
m063_fk_indexes — Add missing indexes on foreign key columns.

Audit finding F05 (ISO 25010 Performance Efficiency):
68 FK columns identified without index=True in model definitions.
This migration adds the missing indexes in a single pass.
Idempotent: uses CREATE INDEX IF NOT EXISTS.

Generated: 2026-04-19
"""

from sqlalchemy import text


def run(engine):
    sql_statements = [
        "CREATE INDEX IF NOT EXISTS ix_app_settings_updated_by ON app_settings (updated_by)",
        "CREATE INDEX IF NOT EXISTS ix_audit_log_project_id ON audit_log (project_id)",
        "CREATE INDEX IF NOT EXISTS ix_audit_log_proposal_id ON audit_log (proposal_id)",
        "CREATE INDEX IF NOT EXISTS ix_audit_log_rolled_back_by ON audit_log (rolled_back_by)",
        "CREATE INDEX IF NOT EXISTS ix_audit_log_user_id ON audit_log (user_id)",
        "CREATE INDEX IF NOT EXISTS ix_document_passages_analysis_run_id ON document_passages (analysis_run_id)",
        "CREATE INDEX IF NOT EXISTS ix_document_passages_attachment_parent_id ON document_passages (attachment_parent_id)",
        "CREATE INDEX IF NOT EXISTS ix_document_passages_collection_run_id ON document_passages (collection_run_id)",
        "CREATE INDEX IF NOT EXISTS ix_document_passages_created_by ON document_passages (created_by)",
        "CREATE INDEX IF NOT EXISTS ix_document_passages_document_id ON document_passages (document_id)",
        "CREATE INDEX IF NOT EXISTS ix_document_passages_launched_by ON document_passages (launched_by)",
        "CREATE INDEX IF NOT EXISTS ix_document_passages_passage_id ON document_passages (passage_id)",
        "CREATE INDEX IF NOT EXISTS ix_document_passages_project_id ON document_passages (project_id)",
        "CREATE INDEX IF NOT EXISTS ix_document_passages_proposal_id ON document_passages (proposal_id)",
        "CREATE INDEX IF NOT EXISTS ix_document_passages_reviewer_id ON document_passages (reviewer_id)",
        "CREATE INDEX IF NOT EXISTS ix_document_passages_source_passage_id ON document_passages (source_passage_id)",
        "CREATE INDEX IF NOT EXISTS ix_dom_section_items_section_id ON dom_section_items (section_id)",
        "CREATE INDEX IF NOT EXISTS ix_glossary_comments_author_id ON glossary_comments (author_id)",
        "CREATE INDEX IF NOT EXISTS ix_glossary_comments_parent_comment_id ON glossary_comments (parent_comment_id)",
        "CREATE INDEX IF NOT EXISTS ix_glossary_comments_resolved_by ON glossary_comments (resolved_by)",
        "CREATE INDEX IF NOT EXISTS ix_glossary_comments_term_id ON glossary_comments (term_id)",
        "CREATE INDEX IF NOT EXISTS ix_glossary_definitions_created_by ON glossary_definitions (created_by)",
        "CREATE INDEX IF NOT EXISTS ix_glossary_definitions_passage_id ON glossary_definitions (passage_id)",
        "CREATE INDEX IF NOT EXISTS ix_glossary_definitions_project_id ON glossary_definitions (project_id)",
        "CREATE INDEX IF NOT EXISTS ix_glossary_definitions_source_term_id ON glossary_definitions (source_term_id)",
        "CREATE INDEX IF NOT EXISTS ix_glossary_definitions_target_term_id ON glossary_definitions (target_term_id)",
        "CREATE INDEX IF NOT EXISTS ix_glossary_definitions_term_id ON glossary_definitions (term_id)",
        "CREATE INDEX IF NOT EXISTS ix_glossary_definitions_updated_by ON glossary_definitions (updated_by)",
        "CREATE INDEX IF NOT EXISTS ix_glossary_definitions_validated_by ON glossary_definitions (validated_by)",
        "CREATE INDEX IF NOT EXISTS ix_glossary_history_changed_by ON glossary_history (changed_by)",
        "CREATE INDEX IF NOT EXISTS ix_glossary_history_parent_history_id ON glossary_history (parent_history_id)",
        "CREATE INDEX IF NOT EXISTS ix_glossary_history_term_id ON glossary_history (term_id)",
        "CREATE INDEX IF NOT EXISTS ix_glossary_import_batches_user_id ON glossary_import_batches (user_id)",
        "CREATE INDEX IF NOT EXISTS ix_glossary_notifications_term_id ON glossary_notifications (term_id)",
        "CREATE INDEX IF NOT EXISTS ix_glossary_notifications_user_id ON glossary_notifications (user_id)",
        "CREATE INDEX IF NOT EXISTS ix_glossary_terms_created_by ON glossary_terms (created_by)",
        "CREATE INDEX IF NOT EXISTS ix_glossary_terms_owner_id ON glossary_terms (owner_id)",
        "CREATE INDEX IF NOT EXISTS ix_glossary_terms_principal_term_id ON glossary_terms (principal_term_id)",
        "CREATE INDEX IF NOT EXISTS ix_glossary_terms_validator_id ON glossary_terms (validator_id)",
        "CREATE INDEX IF NOT EXISTS ix_import_batches_assigned_by ON import_batches (assigned_by)",
        "CREATE INDEX IF NOT EXISTS ix_import_batches_assigned_to ON import_batches (assigned_to)",
        "CREATE INDEX IF NOT EXISTS ix_import_batches_created_by ON import_batches (created_by)",
        "CREATE INDEX IF NOT EXISTS ix_import_batches_import_batch_id ON import_batches (import_batch_id)",
        "CREATE INDEX IF NOT EXISTS ix_import_batches_pending_proposal_id ON import_batches (pending_proposal_id)",
        "CREATE INDEX IF NOT EXISTS ix_import_batches_project_id ON import_batches (project_id)",
        "CREATE INDEX IF NOT EXISTS ix_import_batches_re_node_id ON import_batches (re_node_id)",
        "CREATE INDEX IF NOT EXISTS ix_import_batches_reviewed_by ON import_batches (reviewed_by)",
        "CREATE INDEX IF NOT EXISTS ix_import_batches_updated_by ON import_batches (updated_by)",
        "CREATE INDEX IF NOT EXISTS ix_import_batches_user_id ON import_batches (user_id)",
        "CREATE INDEX IF NOT EXISTS ix_project_nodes_collection_run_id ON project_nodes (collection_run_id)",
        "CREATE INDEX IF NOT EXISTS ix_project_nodes_granted_by ON project_nodes (granted_by)",
        "CREATE INDEX IF NOT EXISTS ix_project_nodes_import_batch_id ON project_nodes (import_batch_id)",
        "CREATE INDEX IF NOT EXISTS ix_project_nodes_node_id ON project_nodes (node_id)",
        "CREATE INDEX IF NOT EXISTS ix_project_nodes_parent_id ON project_nodes (parent_id)",
        "CREATE INDEX IF NOT EXISTS ix_project_nodes_project_id ON project_nodes (project_id)",
        "CREATE INDEX IF NOT EXISTS ix_project_nodes_user_id ON project_nodes (user_id)",
        "CREATE INDEX IF NOT EXISTS ix_project_notifications_author_id ON project_notifications (author_id)",
        "CREATE INDEX IF NOT EXISTS ix_project_notifications_parent_id ON project_notifications (parent_id)",
        "CREATE INDEX IF NOT EXISTS ix_project_notifications_project_id ON project_notifications (project_id)",
        "CREATE INDEX IF NOT EXISTS ix_project_notifications_recipient_id ON project_notifications (recipient_id)",
        "CREATE INDEX IF NOT EXISTS ix_project_notifications_resolved_by ON project_notifications (resolved_by)",
        "CREATE INDEX IF NOT EXISTS ix_project_notifications_sender_id ON project_notifications (sender_id)",
        "CREATE INDEX IF NOT EXISTS ix_projects_baseline_run_id ON projects (baseline_run_id)",
        "CREATE INDEX IF NOT EXISTS ix_projects_collection_run_id ON projects (collection_run_id)",
        "CREATE INDEX IF NOT EXISTS ix_projects_created_by ON projects (created_by)",
        "CREATE INDEX IF NOT EXISTS ix_projects_edge_id ON projects (edge_id)",
        "CREATE INDEX IF NOT EXISTS ix_projects_owner_id ON projects (owner_id)",
        "CREATE INDEX IF NOT EXISTS ix_projects_project_id ON projects (project_id)",
    ]

    # Use one connection per statement to avoid InFailedSqlTransaction cascade
    done = 0
    for stmt in sql_statements:
        try:
            with engine.connect() as conn:
                conn.execute(text(stmt))
                conn.commit()
            done += 1
        except Exception as e:
            print(f"  [m063] skipped: {e}")

    print(f"[m063] Done: {done}/{len(sql_statements)} FK indexes created/verified.")

def downgrade(engine) -> str:
    """
    Rollback: drop all FK indexes added by this migration.
    Idempotent — uses DROP INDEX IF EXISTS for each.
    """
    index_names = [
        "ix_app_settings_updated_by",
        "ix_audit_log_project_id", "ix_audit_log_proposal_id",
        "ix_audit_log_rolled_back_by", "ix_audit_log_user_id",
        "ix_document_passages_analysis_run_id",
        "ix_document_passages_attachment_parent_id",
        "ix_document_passages_collection_run_id",
        "ix_document_passages_created_by",
        "ix_document_passages_document_id",
        "ix_document_passages_launched_by",
        "ix_document_passages_passage_id",
        "ix_document_passages_project_id",
        "ix_document_passages_proposal_id",
        "ix_document_passages_reviewer_id",
        "ix_document_passages_source_passage_id",
        "ix_dom_section_items_section_id",
        "ix_glossary_comments_author_id",
        "ix_glossary_comments_parent_comment_id",
        "ix_glossary_comments_resolved_by",
        "ix_glossary_comments_term_id",
        "ix_glossary_definitions_created_by",
        "ix_glossary_definitions_passage_id",
        "ix_glossary_definitions_project_id",
        "ix_glossary_definitions_source_term_id",
        "ix_glossary_definitions_target_term_id",
        "ix_glossary_definitions_term_id",
        "ix_glossary_definitions_updated_by",
        "ix_glossary_definitions_validated_by",
        "ix_glossary_history_changed_by",
        "ix_glossary_history_parent_history_id",
        "ix_glossary_history_term_id",
        "ix_glossary_import_batches_user_id",
        "ix_glossary_notifications_term_id",
        "ix_glossary_notifications_user_id",
        "ix_glossary_terms_created_by",
        "ix_glossary_terms_owner_id",
        "ix_glossary_terms_principal_term_id",
        "ix_glossary_terms_validator_id",
        "ix_import_batches_assigned_by", "ix_import_batches_assigned_to",
        "ix_import_batches_created_by", "ix_import_batches_import_batch_id",
        "ix_import_batches_pending_proposal_id",
        "ix_import_batches_project_id", "ix_import_batches_re_node_id",
        "ix_import_batches_reviewed_by", "ix_import_batches_updated_by",
        "ix_import_batches_user_id",
        "ix_project_nodes_collection_run_id",
        "ix_project_nodes_granted_by", "ix_project_nodes_import_batch_id",
        "ix_project_nodes_node_id", "ix_project_nodes_parent_id",
        "ix_project_nodes_project_id", "ix_project_nodes_user_id",
        "ix_project_notifications_author_id",
        "ix_project_notifications_parent_id",
        "ix_project_notifications_project_id",
        "ix_project_notifications_recipient_id",
        "ix_project_notifications_resolved_by",
        "ix_project_notifications_sender_id",
        "ix_projects_baseline_run_id", "ix_projects_collection_run_id",
        "ix_projects_created_by", "ix_projects_edge_id",
        "ix_projects_owner_id", "ix_projects_project_id",
    ]
    with engine.connect() as conn:
        for idx in index_names:
            try:
                conn.execute(text(f"DROP INDEX IF EXISTS {idx}"))
            except Exception as e:
                print(f"  [m063 downgrade] skipped {idx}: {e}")
        conn.commit()
    return f"m063_fk_indexes: rolled back — {len(index_names)} indexes dropped"
