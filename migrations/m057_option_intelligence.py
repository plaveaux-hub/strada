"""
m057_option_intelligence — DOM-DL Option Intelligence (WP5)

Creates:
  action_levers            — six DOM-DL lever reference rows per project
  lever_action_templates   — reusable action patterns per lever
  decision_options         — candidate options per case (2–5 per qualified case)
  option_lever_actions     — join: which templates each option activates
  eligibility_checks       — eliminatory filter (compliance/risk/policy/criticality)
  usability_scores         — weighted value profile per option (4 sub-criteria)
  feasibility_scores       — execution viability per option (6 sub-criteria + AI multiplier)

No existing tables are modified.  All new tables reference existing
objects (projects, decision_cases, users, lever_action_templates)
via nullable or non-nullable FKs as appropriate.

Seeding:
  For every existing project, creates the six ActionLever rows.
  Existing decision_cases are not backfilled (options are always
  generated forward from the case qualification step).

Idempotent: every CREATE TABLE uses IF NOT EXISTS; every index uses
IF NOT EXISTS; lever seeding is guarded by a SELECT count check.
Safe to re-run on an already-migrated database.
"""

from sqlalchemy import text
from sqlalchemy.engine import Engine
from migrations._dialect import pk_col

# Canonical lever definitions — label + description + sort order
_LEVERS = [
    ("People",   "Workforce, skills, roles and responsibilities",                   1),
    ("Process",  "Governance workflows, operating procedures and controls",         2),
    ("System",   "Technology platforms, tools and integrations",                    3),
    ("Data",     "Data assets, pipelines, quality and lineage",                     4),
    ("Budget",   "Funding allocation, cost envelope and investment decisions",      5),
    ("Roadmap",  "Milestones, sequencing and programme prioritisation",             6),
]


def run(engine: Engine) -> str:

    with engine.connect() as conn:

        # ── 1. action_levers ──────────────────────────────────────────────
        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS action_levers (
                id           {pk_col(engine)},
                project_id   INTEGER NOT NULL REFERENCES projects(id),
                lever_name   TEXT    NOT NULL,
                description  TEXT,
                is_active    INTEGER NOT NULL DEFAULT 1,
                sort_order   INTEGER NOT NULL DEFAULT 0,
                tenant_id    TEXT    NOT NULL DEFAULT 'default',
                created_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE (project_id, lever_name)
            )
        """))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_action_levers_project "
            "ON action_levers(project_id)"
        ))
        conn.commit()

        # ── 2. lever_action_templates ─────────────────────────────────────
        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS lever_action_templates (
                id                      {pk_col(engine)},
                lever_id                INTEGER NOT NULL REFERENCES action_levers(id),
                project_id              INTEGER NOT NULL REFERENCES projects(id),
                category                TEXT    NOT NULL,
                label                   TEXT    NOT NULL,
                description             TEXT,
                resource_type           TEXT,
                resource_delta          REAL,
                effort_days             REAL,
                reversible              INTEGER NOT NULL DEFAULT 1,
                requires_approval_level TEXT,
                tags                    TEXT,
                is_active               INTEGER NOT NULL DEFAULT 1,
                tenant_id               TEXT    NOT NULL DEFAULT 'default',
                created_by              INTEGER REFERENCES users(id),
                created_at              TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at              TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_lever_action_templates_lever "
            "ON lever_action_templates(lever_id)"
        ))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_lever_action_templates_project "
            "ON lever_action_templates(project_id)"
        ))
        conn.commit()

        # ── 3. decision_options ───────────────────────────────────────────
        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS decision_options (
                id                   {pk_col(engine)},
                case_id              INTEGER NOT NULL REFERENCES decision_cases(id),

                -- Identity
                title                TEXT    NOT NULL,
                description          TEXT,
                variant              TEXT    NOT NULL DEFAULT 'medium',
                status               TEXT    NOT NULL DEFAULT 'draft',

                -- Structured rationale
                hypotheses           TEXT,
                dependencies         TEXT,
                critical_resources   TEXT,
                conflict_flags       TEXT,

                -- Pareto / satisficing (set by WP7)
                pareto_rank          INTEGER,
                delta_of_perfection  REAL,
                reversibility_score  REAL,

                -- Generator provenance
                auto_generated       INTEGER NOT NULL DEFAULT 1,
                generator_run        INTEGER,

                -- Analyst
                analyst_note         TEXT,
                rejection_reason     TEXT,

                -- Audit
                tenant_id            TEXT    NOT NULL DEFAULT 'default',
                created_by           INTEGER REFERENCES users(id),
                created_at           TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at           TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_decision_options_case "
            "ON decision_options(case_id)"
        ))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_decision_options_status "
            "ON decision_options(status)"
        ))
        conn.commit()

        # ── 4. option_lever_actions ───────────────────────────────────────
        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS option_lever_actions (
                id                {pk_col(engine)},
                option_id         INTEGER NOT NULL REFERENCES decision_options(id),
                template_id       INTEGER          REFERENCES lever_action_templates(id),
                lever_name        TEXT    NOT NULL,
                action_label      TEXT    NOT NULL,
                quantity_override REAL,
                note              TEXT,
                created_at        TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_option_lever_actions_option "
            "ON option_lever_actions(option_id)"
        ))
        conn.commit()

        # ── 5. eligibility_checks ─────────────────────────────────────────
        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS eligibility_checks (
                id                       {pk_col(engine)},
                option_id                INTEGER NOT NULL UNIQUE REFERENCES decision_options(id),
                result                   TEXT    NOT NULL DEFAULT 'passed',
                compliance_ok            INTEGER NOT NULL DEFAULT 1,
                risk_tolerance_ok        INTEGER NOT NULL DEFAULT 1,
                policy_compatibility_ok  INTEGER NOT NULL DEFAULT 1,
                strategic_criticality_ok INTEGER NOT NULL DEFAULT 1,
                criteria_detail          TEXT,
                conditions               TEXT,
                elimination_reason       TEXT,
                tenant_id                TEXT    NOT NULL DEFAULT 'default',
                evaluated_by             INTEGER REFERENCES users(id),
                evaluated_at             TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at               TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_eligibility_checks_option "
            "ON eligibility_checks(option_id)"
        ))
        conn.commit()

        # ── 6. usability_scores ───────────────────────────────────────────
        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS usability_scores (
                id                        {pk_col(engine)},
                option_id                 INTEGER NOT NULL UNIQUE REFERENCES decision_options(id),
                reusability               REAL,
                governability             REAL,
                cost_value_ratio          REAL,
                feature_unlock_potential  REAL,
                total_score               REAL,
                weights                   TEXT,
                meets_threshold           INTEGER,
                threshold_used            REAL,
                value_deficits            TEXT,
                scoring_notes             TEXT,
                tenant_id                 TEXT    NOT NULL DEFAULT 'default',
                evaluated_by              INTEGER REFERENCES users(id),
                evaluated_at              TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at                TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_usability_scores_option "
            "ON usability_scores(option_id)"
        ))
        conn.commit()

        # ── 7. feasibility_scores ─────────────────────────────────────────
        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS feasibility_scores (
                id                          {pk_col(engine)},
                option_id                   INTEGER NOT NULL UNIQUE REFERENCES decision_options(id),
                dependencies_bound          REAL,
                data_prerequisites_met      REAL,
                skill_prerequisites_met     REAL,
                budget_available            REAL,
                effort_absorbable           REAL,
                ai_deployability            REAL,
                ai_deployability_multiplier REAL    DEFAULT 1.0,
                total_score                 REAL,
                weights                     TEXT,
                meets_threshold             INTEGER,
                threshold_used              REAL,
                resource_dependency_map     TEXT,
                fragility_flags             TEXT,
                scoring_notes               TEXT,
                tenant_id                   TEXT    NOT NULL DEFAULT 'default',
                evaluated_by                INTEGER REFERENCES users(id),
                evaluated_at                TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at                  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_feasibility_scores_option "
            "ON feasibility_scores(option_id)"
        ))
        conn.commit()

        # ── 8. Seed ActionLevers for every existing project ───────────────
        projects = conn.execute(
            text("SELECT id FROM projects ORDER BY id")
        ).fetchall()

        seeded_projects = 0
        for (proj_id,) in projects:
            # Check if levers already seeded for this project
            count = conn.execute(
                text("SELECT COUNT(*) FROM action_levers WHERE project_id = :pid"),
                {"pid": proj_id},
            ).scalar()
            if count and count > 0:
                continue  # already seeded — skip

            for lever_name, description, sort_order in _LEVERS:
                conn.execute(text("""
                    INSERT INTO action_levers
                        (project_id, lever_name, description, is_active, sort_order, tenant_id, created_at)
                    VALUES
                        (:pid, :name, :desc, 1, :sort, 'default', CURRENT_TIMESTAMP) ON CONFLICT DO NOTHING
                """), {
                    "pid":  proj_id,
                    "name": lever_name,
                    "desc": description,
                    "sort": sort_order,
                })
            seeded_projects += 1

        conn.commit()

    return (
        "m057_option_intelligence: created action_levers, lever_action_templates, "
        "decision_options, option_lever_actions, eligibility_checks, "
        "usability_scores, feasibility_scores with all indexes; "
        f"seeded 6 ActionLevers for {seeded_projects} existing project(s)"
    )
