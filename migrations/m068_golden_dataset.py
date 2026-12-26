"""
m068_golden_dataset — R-LLM-2

Creates the golden_signals table: a curated set of signals manually
annotated as ground truth for pipeline quality evaluation.

Each golden signal records:
  - The source signal id (reference to a real Signal from the corpus)
  - The annotator's judgment on whether that signal is "correct"
  - The expected DC anchor (what it should have been anchored to)
  - Annotation notes

This table is the prerequisite for:
  - R-LLM-3 (recall@k measurement on RAG retrievals)
  - R-LLM-4 (backend equivalence audit)
  - R-LLM-7 (A/B prompt testing evaluation)
"""
from sqlalchemy import text
from migrations._dialect import pk_col


def upgrade(engine) -> str:
    with engine.connect() as conn:
        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS golden_signals (
                id              {pk_col(engine)},
                project_id      INTEGER NOT NULL REFERENCES projects(id),

                -- Reference to the real signal (if annotating an existing one)
                signal_id       INTEGER REFERENCES signals(id),

                -- Manual annotation
                judgment        TEXT NOT NULL DEFAULT 'correct',
                -- correct | false_positive | misclassified | incomplete

                expected_dc_anchor_id   TEXT,     -- what the DC anchor should be
                expected_ppsd_dimension TEXT,
                expected_direction      TEXT,
                expected_intensity      TEXT,

                -- Golden signal description (can differ from signal.description
                -- when annotator wants to capture the ideal formulation)
                description     TEXT,
                raw_excerpt     TEXT,             -- source passage excerpt

                -- Annotation metadata
                annotated_by    INTEGER REFERENCES users(id),
                annotated_at    TEXT DEFAULT CURRENT_TIMESTAMP,
                notes           TEXT,

                -- Corpus run provenance (for computing retrieval metrics)
                analysis_run_id INTEGER REFERENCES analysis_runs(id),
                source_passage_id INTEGER REFERENCES document_passages(id),

                tenant_id       TEXT DEFAULT 'default',
                created_at      TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_golden_project ON golden_signals(project_id)"
        ))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_golden_signal ON golden_signals(signal_id)"
        ))
        conn.commit()
    return "m068_golden_dataset: golden_signals table + 2 indexes created"


def downgrade(engine) -> str:
    with engine.connect() as conn:
        conn.execute(text("DROP TABLE IF EXISTS golden_signals"))
        conn.commit()
    return "m068_golden_dataset: rolled back"

# Runner alias — STRADA migration runner expects run(engine)
run = upgrade
