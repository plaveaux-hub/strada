"""
m009 — Signal & passage extensions for document analysis v2.

Adds document_maturity, corpus_order, content_type, signal_class,
temporal_status, tension tracking columns.
Wraps: packages/documents/migrations/v015_signal_extensions.py
"""

def run(engine):
    from packages.documents.migrations.v015_signal_extensions import run as migrate
    result = migrate(engine)
    count = result.get("columns_added", 0)
    return f"{count} columns added" if count > 0 else "already up to date"
