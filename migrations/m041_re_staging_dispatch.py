"""
m041_re_staging_dispatch — RE Import Staging + Dispatch Workflow (v0.35)

Creates:
  re_staging          — staged RE rows (pre-commit, with AI qualification)
  re_dispatch_rules   — project-level rules for auto-assigning staged RE to analysts

Adds to projects:
  jira_url, jira_token, jira_project_key  — Jira connector config (encrypted at app level)
  servicenow_url, servicenow_token        — ServiceNow connector config
  re_relevance_threshold                  — minimum dc_relevance_score for auto-selection (default 0.5)

Non-destructive: all new. No existing tables modified destructively.
"""

from sqlalchemy import text
from sqlalchemy.engine import Engine
from migrations._dialect import pk_col


def run(engine: Engine) -> str:
    with engine.connect() as conn:

        # ── re_staging ────────────────────────────────────────────────────────
        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS re_staging (
                id                  {pk_col(engine)},
                project_id          INTEGER NOT NULL REFERENCES projects(id),
                import_batch_id     INTEGER REFERENCES import_batches(id),

                -- Raw fields from source
                raw_name            TEXT    NOT NULL,
                raw_description     TEXT,
                raw_external_ref    TEXT,
                raw_source_domain   TEXT,
                source_subtype      TEXT,
                source_origin       TEXT,   -- "excel:filename.xlsx" | "jira:KEY" | "servicenow:group"

                -- AI qualification
                suggested_subtype   TEXT
                    CHECK(suggested_subtype IS NULL OR suggested_subtype IN
                          ('programme','mvp','change_request','dc_initiative')),
                dc_relevance_score  REAL    DEFAULT 0.0,
                dc_relevance_reason TEXT,
                ai_status           TEXT    NOT NULL DEFAULT 'pending'
                    CHECK(ai_status IN ('pending','processing','done','error')),
                ai_error            TEXT,

                -- Dispatch
                assigned_to         INTEGER REFERENCES users(id),
                assignment_mode     TEXT    DEFAULT 'exclusive'
                    CHECK(assignment_mode IN ('exclusive','collaborative')),

                -- Analyst decision
                analyst_subtype     TEXT
                    CHECK(analyst_subtype IS NULL OR analyst_subtype IN
                          ('programme','mvp','change_request','dc_initiative')),
                analyst_decision    TEXT
                    CHECK(analyst_decision IS NULL OR analyst_decision IN
                          ('selected','rejected','deferred')),
                reviewed_by         INTEGER REFERENCES users(id),
                reviewed_at         TIMESTAMP,

                -- Lifecycle
                status              TEXT    NOT NULL DEFAULT 'staged'
                    CHECK(status IN ('staged','committed','archived')),

                created_at          TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at          TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """))

        for idx_stmt in [
            "CREATE INDEX IF NOT EXISTS ix_re_staging_project   ON re_staging (project_id)",
            "CREATE INDEX IF NOT EXISTS ix_re_staging_assigned  ON re_staging (assigned_to)",
            "CREATE INDEX IF NOT EXISTS ix_re_staging_batch     ON re_staging (import_batch_id)",
            "CREATE INDEX IF NOT EXISTS ix_re_staging_ai_status ON re_staging (ai_status)",
            "CREATE INDEX IF NOT EXISTS ix_re_staging_status    ON re_staging (status)",
        ]:
            conn.execute(text(idx_stmt))

        # ── re_dispatch_rules ─────────────────────────────────────────────────
        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS re_dispatch_rules (
                id              {pk_col(engine)},
                project_id      INTEGER NOT NULL REFERENCES projects(id),

                rule_name       TEXT    NOT NULL,
                priority        INTEGER NOT NULL DEFAULT 10,
                -- Lower = evaluated first. Rules are sorted ASC on priority.

                criterion_type  TEXT    NOT NULL
                    CHECK(criterion_type IN ('domain','re_type','dc_score','origin')),
                criterion_value TEXT    NOT NULL,
                -- domain    : "Finance" | "HR" | etc.  (case-insensitive match)
                -- re_type   : "programme" | "mvp" | "change_request" | "dc_initiative"
                -- dc_score  : "0.6" (float threshold — score >= value matches)
                -- origin    : "jira:PROJ-KEY" | "excel:filename" | "servicenow:group"

                assignment_mode TEXT    NOT NULL DEFAULT 'exclusive'
                    CHECK(assignment_mode IN ('exclusive','collaborative')),
                assigned_to     INTEGER REFERENCES users(id),
                -- NULL = unassigned pool (visible to all analysts)

                is_active       INTEGER NOT NULL DEFAULT 1,
                created_by      INTEGER REFERENCES users(id),
                created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,

                UNIQUE(project_id, rule_name)
            )
        """))

        conn.execute(text("""
            CREATE INDEX IF NOT EXISTS ix_re_dispatch_rules_project
            ON re_dispatch_rules (project_id, priority)
        """))

        # ── Project connector settings (Jira + ServiceNow + RE threshold) ─────
        for stmt in [
            "ALTER TABLE projects ADD COLUMN jira_url           TEXT",
            "ALTER TABLE projects ADD COLUMN jira_token         TEXT",
            "ALTER TABLE projects ADD COLUMN jira_project_key   TEXT",
            "ALTER TABLE projects ADD COLUMN servicenow_url     TEXT",
            "ALTER TABLE projects ADD COLUMN servicenow_token   TEXT",
            "ALTER TABLE projects ADD COLUMN re_relevance_threshold REAL DEFAULT 0.5",
        ]:
            try:
                conn.execute(text(stmt))
            except Exception:
                pass  # column already exists — idempotent

        conn.commit()

    return "m041 applied: re_staging + re_dispatch_rules + project connector fields"
