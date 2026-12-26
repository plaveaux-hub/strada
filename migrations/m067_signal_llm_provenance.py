from sqlalchemy import inspect as sa_inspect
"""
m067_signal_llm_provenance — R-LLM-8

Adds three provenance columns to the signals table so every signal
can be audited back to the exact LLM configuration that produced it.

  llm_backend      TEXT   — 'anthropic' | 'ollama' | 'mock'
  llm_model_id     TEXT   — e.g. 'claude-sonnet-4-5' | 'mistral'
  llm_prompt_ver   TEXT   — short hash or label of NODE_DETECTION_SYSTEM_PROMPT

All nullable — old signals remain unaffected.
Migration is idempotent (safe to re-run).
"""
from sqlalchemy import text


def upgrade(engine) -> str:
    with engine.connect() as conn:
        # Add columns only if they don't already exist (SQLite doesn't support
        # IF NOT EXISTS for ALTER TABLE, so we check the column list first)
        cols = {c["name"] for c in sa_inspect(conn).get_columns("signals")}
        if "llm_backend" not in cols:
            conn.execute(text("ALTER TABLE signals ADD COLUMN llm_backend TEXT"))
        if "llm_model_id" not in cols:
            conn.execute(text("ALTER TABLE signals ADD COLUMN llm_model_id TEXT"))
        if "llm_prompt_ver" not in cols:
            conn.execute(text("ALTER TABLE signals ADD COLUMN llm_prompt_ver TEXT"))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_signals_llm_backend ON signals(llm_backend)"
        ))
        conn.commit()
    return "m067_signal_llm_provenance: 3 columns + 1 index added to signals"


def downgrade(engine) -> str:
    # SQLite doesn't support DROP COLUMN (pre-3.35) — document only
    return "m067 downgrade: SQLite — drop columns manually if needed"

# Runner alias — STRADA migration runner expects run(engine)
run = upgrade
