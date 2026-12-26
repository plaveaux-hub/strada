"""
m111_audit_fk_indexes.py
========================
Indexes on foreign-key columns that are filtered or joined on but had none (ISO 25010 audit,
28 November 2026): background tasks per project, causal tree edges, calibration and golden
signals per analysis run, ticket log per signal, and the diagnosis tables.

Each index is created only when its table and column exist. Idempotent.
"""
from sqlalchemy import inspect, text

MIGRATION_ID = "m111_audit_fk_indexes"
DEPENDS_ON = ["m110_expert_diagnosis"]

INDEXES = [
    ("background_tasks", "project_id"),
    ("causal_edges", "source_node_id"),
    ("causal_edges", "target_node_id"),
    ("signal_calibration_log", "analysis_run_id"),
    ("golden_signals", "analysis_run_id"),
    ("ticket_ingestion_log", "signal_id"),
    ("diag_pattern_signatures", "dc_anchor_id"),
    ("diag_hypotheses", "pattern_id"),
    ("diag_hypotheses", "dc_anchor_id"),
    ("diag_runs", "assessment_id"),
    ("dc_mappings", "project_node_id"),
    ("glossary_comments", "term_id"),
    ("glossary_notifications", "term_id"),
]


def run(engine) -> dict:
    done = []
    insp = inspect(engine)
    tables = set(insp.get_table_names())
    with engine.begin() as conn:
        for table, column in INDEXES:
            if table not in tables:
                continue
            if column not in {c["name"] for c in insp.get_columns(table)}:
                continue
            name = f"ix_{table}_{column}"
            if any(ix.get("name") == name or (ix.get("column_names") or [None])[0] == column
                   for ix in insp.get_indexes(table)):
                continue
            conn.execute(text(f'CREATE INDEX IF NOT EXISTS "{name}" ON "{table}" ("{column}")'))
            done.append(name)
    return {"migration": MIGRATION_ID, "done": done}


upgrade = run
