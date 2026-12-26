"""
m065_ai_policy_profile.py

DOM-DL Gap 2: AI Policy Profile — versioned, dated, authorised by a named role.

Le papier DOM-DL (Laveaux 2026, §5.4) exige que le profil AI Policy soit :
  - Versioned (each revision = new row)
  - Dated and authorised by a named role
  - Propagated to re-evaluation of active options on each revision
  - Storing: strategic posture, regulatory constraints,
    deployability thresholds per component

Remplace le simple setting scalaire dom_dl.ai_policy.multiplier
by a fully-fledged governance object.
"""
from sqlalchemy import text
from migrations._dialect import pk_col


def run(engine):
    with engine.begin() as conn:
        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS ai_policy_profiles (
                id                      {pk_col(engine)},
                project_id              INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,

                -- Versioning (each revision = new row; only one active per project)
                version                 VARCHAR(20)  NOT NULL DEFAULT '1.0',
                is_active               BOOLEAN      NOT NULL DEFAULT true,
                effective_date          DATE         NOT NULL,
                superseded_date         DATE,

                -- Authorization (HITL P1 — CDO level required to revise the profile)
                authorized_by_user_id   INTEGER REFERENCES users(id) ON DELETE SET NULL,
                authorized_by_name      VARCHAR(200),
                authorization_role      VARCHAR(50)  NOT NULL DEFAULT 'cdo',

                -- Strategic posture
                -- low | moderate | progressive | advanced
                ai_posture              VARCHAR(20)  NOT NULL DEFAULT 'moderate',

                -- Regulatory scope (JSON list of applicable frameworks)
                -- ["EU_AI_Act", "NIST_AI_RMF", "ISO_42001", "DORA", ...]
                regulatory_scope        TEXT,

                -- Component-level deployability (JSON dict)
                -- {{component: {{level: "augmentation|acceleration|unblocking",
                --              approved: bool, approval_deadline: date|null}}}}
                component_deployability TEXT,

                -- Global multiplier applied to FeasibilityScore.ai_deployability
                -- 0.5 (very restrictive) → 1.5 (progressive)
                global_multiplier       REAL         NOT NULL DEFAULT 1.0,

                -- Deployability sufficiency threshold (below = option conditioned)
                deployability_threshold REAL         NOT NULL DEFAULT 0.6,

                -- Governance constraints (free text + JSON)
                constraints_narrative   TEXT,
                constraints_json        TEXT,

                -- Change record
                revision_reason         TEXT,
                revision_note           TEXT,

                -- Propagation tracking
                -- JSON list of option_ids re-evaluated after this revision
                propagated_to_options   TEXT,
                propagated_at           TIMESTAMP,

                -- Audit
                tenant_id               VARCHAR(50)  NOT NULL DEFAULT 'default',
                created_at              TIMESTAMP     NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at              TIMESTAMP     NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """))
        conn.execute(text("""
            CREATE INDEX IF NOT EXISTS ix_ai_policy_profiles_project
                ON ai_policy_profiles(project_id)
        """))
        conn.execute(text("""
            CREATE INDEX IF NOT EXISTS ix_ai_policy_profiles_active
                ON ai_policy_profiles(project_id, is_active)
        """))


def downgrade(engine) -> str:
    """
    Rollback: drop ai_policy_profiles table and its indexes.
    Safe because the table was created entirely by this migration.
    """
    with engine.connect() as conn:
        conn.execute(text("DROP INDEX IF EXISTS ix_ai_policy_profiles_active"))
        conn.execute(text("DROP INDEX IF EXISTS ix_ai_policy_profiles_project"))
        conn.execute(text("DROP TABLE IF EXISTS ai_policy_profiles"))
        conn.commit()
    return "m065_ai_policy_profile: rolled back — ai_policy_profiles dropped"

