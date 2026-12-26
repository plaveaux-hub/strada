"""
m001 — Glossary domain collections.

Creates project_glossary_domains table, activates DOM for existing projects.
Wraps: packages/glossary/migrations/add_domains.py
"""

def run(engine):
    from packages.glossary.migrations.add_domains import migrate
    real_engine = engine.get_engine() if hasattr(engine, "get_engine") else engine
    migrate(engine)
    return "project_glossary_domains table"
