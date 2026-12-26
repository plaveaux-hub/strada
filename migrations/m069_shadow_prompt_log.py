"""
m069_shadow_prompt_log — R-LLM-7

Creates the shadow_prompt_log table which records A/B comparisons
between champion (NODE_DETECTION_SYSTEM_PROMPT) and challenger
(NODE_DETECTION_SYSTEM_PROMPT_B) prompt runs on the same passage.

Each row captures:
  - The passage and analysis run context
  - Signal counts from champion vs challenger
  - DC anchor overlap (intersection/union)
  - Whether the challenger was promoted (future use)
"""
from sqlalchemy import text
from migrations._dialect import pk_col


def upgrade(engine) -> str:
    with engine.connect() as conn:
        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS shadow_prompt_log (
                id              {pk_col(engine)},
                project_id      INTEGER NOT NULL,
                analysis_run_id INTEGER,
                passage_id      INTEGER,

                -- Champion (A)
                champion_prompt_ver TEXT,
                champion_signals    INTEGER DEFAULT 0,
                champion_dc_anchors TEXT,   -- JSON list of dc_anchor_ids

                -- Challenger (B)
                challenger_prompt_ver TEXT,
                challenger_signals    INTEGER DEFAULT 0,
                challenger_dc_anchors TEXT,  -- JSON list of dc_anchor_ids

                -- Divergence metrics
                dc_overlap_pct      REAL,    -- intersection/union of DC anchors
                signal_count_delta  INTEGER, -- challenger - champion signal count

                -- Metadata
                logged_at       TEXT DEFAULT CURRENT_TIMESTAMP,
                promoted        INTEGER DEFAULT 0   -- 1 if challenger was promoted
            )
        """))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_spl_project ON shadow_prompt_log(project_id)"
        ))
        conn.commit()
    return "m069_shadow_prompt_log: table + index created"


def downgrade(engine) -> str:
    with engine.connect() as conn:
        conn.execute(text("DROP TABLE IF EXISTS shadow_prompt_log"))
        conn.commit()
    return "m069_shadow_prompt_log: rolled back"

# Runner alias — STRADA migration runner expects run(engine)
run = upgrade
