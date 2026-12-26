"""
m003 — Multilingual glossary support.

Adds auto_translated, translation_model to glossary_definitions.
Adds language to project_documents.
Wraps: packages/glossary/migrations/v0155_translation_columns.py
"""

def run(engine):
    from packages.glossary.migrations.v0155_translation_columns import run as migrate
    real_engine = engine.get_engine() if hasattr(engine, 'get_engine') else engine
    migrate(real_engine)
    return "translation columns"
