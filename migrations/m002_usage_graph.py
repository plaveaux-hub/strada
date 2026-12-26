"""
m002 — Semantic usage graph columns.

Adds columns to glossary_relations, creates term_mentions table.
Wraps: packages/glossary/migrations/add_usage_graph_columns.py
"""

def run(engine):
    from packages.glossary.migrations.add_usage_graph_columns import migrate
    # Unwrap _EngineProxy to get the real SQLAlchemy engine
    real_engine = engine.get_engine() if hasattr(engine, 'get_engine') else engine
    migrate(real_engine)
    return "usage graph columns + term_mentions table"
