"""
m056_decision_core — DOM-DL Decision Grammar (WP1)

Creates:
  decision_cases    — pivot unit of the DOM-DL decision loop
  causal_trees      — versioned causal structures per case
  causal_nodes      — typed nodes inside a causal tree
  causal_edges      — directed relationships between causal nodes
  decision_briefs   — structured, freezable briefing documents per case
  impact_triages    — computed authority-level routing per case

No existing tables are modified.  All new tables reference existing
objects (projects, collection_runs, signals, signal_tensions, users,
dom_nodes) via nullable or non-nullable FKs as appropriate.

Idempotent: every CREATE TABLE uses IF NOT EXISTS; every index uses
IF NOT EXISTS.  Safe to re-run on an already-migrated database.
"""

from sqlalchemy import text
from sqlalchemy.engine import Engine
from migrations._dialect import pk_col


def run(engine: Engine) -> str:

    with engine.connect() as conn:

        # ── 1. decision_cases ─────────────────────────────────────────────
        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS decision_cases (
                id                  {pk_col(engine)},

                -- Project context
                project_id          INTEGER NOT NULL REFERENCES projects(id),
                collection_run_id   INTEGER          REFERENCES collection_runs(id),

                -- Trigger provenance (at most one populated)
                signal_id           INTEGER          REFERENCES signals(id),
                tension_id          INTEGER          REFERENCES signal_tensions(id),

                -- Classification
                trigger_type        TEXT    NOT NULL DEFAULT 'continuous',
                severity            TEXT,
                impact_scope        TEXT,
                title               TEXT    NOT NULL,
                description         TEXT,

                -- Ownership
                owner_id            INTEGER          REFERENCES users(id),

                -- State machine
                status              TEXT    NOT NULL DEFAULT 'draft',
                status_changed_at   TIMESTAMP,
                abandoned_reason    TEXT,

                -- No-option flag (set by WP6 Option Generator)
                no_option_detected  INTEGER NOT NULL DEFAULT 0,

                -- Audit
                tenant_id           TEXT    NOT NULL DEFAULT 'default',
                created_by          INTEGER          REFERENCES users(id),
                created_at          TIMESTAMP         DEFAULT CURRENT_TIMESTAMP,
                updated_at          TIMESTAMP         DEFAULT CURRENT_TIMESTAMP
            )
        """))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_decision_cases_project "
            "ON decision_cases(project_id)"
        ))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_decision_cases_status "
            "ON decision_cases(status)"
        ))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_decision_cases_signal "
            "ON decision_cases(signal_id)"
        ))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_decision_cases_tension "
            "ON decision_cases(tension_id)"
        ))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_decision_cases_owner "
            "ON decision_cases(owner_id)"
        ))
        conn.commit()

        # ── 2. causal_trees ───────────────────────────────────────────────
        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS causal_trees (
                id               {pk_col(engine)},
                case_id          INTEGER NOT NULL REFERENCES decision_cases(id),

                -- Versioning
                version          INTEGER NOT NULL DEFAULT 1,
                is_current       INTEGER NOT NULL DEFAULT 1,
                auto_generated   INTEGER NOT NULL DEFAULT 1,
                snapshot_label   TEXT,

                -- Summary (denormalised for brief generation)
                root_cause_summary TEXT,
                cascade_summary    TEXT,

                -- Audit
                created_by       INTEGER REFERENCES users(id),
                created_at       TIMESTAMP DEFAULT CURRENT_TIMESTAMP,

                UNIQUE (case_id, version)
            )
        """))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_causal_trees_case "
            "ON causal_trees(case_id)"
        ))
        conn.commit()

        # ── 3. causal_nodes ───────────────────────────────────────────────
        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS causal_nodes (
                id               {pk_col(engine)},
                tree_id          INTEGER NOT NULL REFERENCES causal_trees(id),

                -- Type and label
                node_type        TEXT    NOT NULL,
                label            TEXT    NOT NULL,
                description      TEXT,
                is_root_cause    INTEGER NOT NULL DEFAULT 0,

                -- Optional references to existing STRADA objects
                ref_signal_id    INTEGER REFERENCES signals(id),
                ref_tension_id   INTEGER REFERENCES signal_tensions(id),
                ref_dc_anchor_id TEXT    REFERENCES dom_nodes(id),

                -- Analyst metadata
                severity_estimate TEXT,
                analyst_note      TEXT,

                -- Audit
                created_at       TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at       TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_causal_nodes_tree "
            "ON causal_nodes(tree_id)"
        ))
        conn.commit()

        # ── 4. causal_edges ───────────────────────────────────────────────
        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS causal_edges (
                id             {pk_col(engine)},
                tree_id        INTEGER NOT NULL REFERENCES causal_trees(id),
                source_node_id INTEGER NOT NULL REFERENCES causal_nodes(id),
                target_node_id INTEGER NOT NULL REFERENCES causal_nodes(id),

                -- Edge metadata
                edge_type      TEXT    NOT NULL DEFAULT 'causes',
                weight         REAL,
                label          TEXT,
                analyst_note   TEXT,

                -- Audit
                created_at     TIMESTAMP DEFAULT CURRENT_TIMESTAMP,

                UNIQUE (tree_id, source_node_id, target_node_id)
            )
        """))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_causal_edges_tree "
            "ON causal_edges(tree_id)"
        ))
        conn.commit()

        # ── 5. decision_briefs ────────────────────────────────────────────
        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS decision_briefs (
                id               {pk_col(engine)},
                case_id          INTEGER NOT NULL UNIQUE REFERENCES decision_cases(id),

                -- Content
                title            TEXT    NOT NULL,
                sections         TEXT,       -- JSON dict (see DecisionBrief docstring)
                source_artefacts TEXT,       -- JSON list of {{type, id, label}}
                analyst_notes    TEXT,

                -- Status
                status           TEXT    NOT NULL DEFAULT 'draft',
                snapshot_at      TIMESTAMP,

                -- Audit
                tenant_id        TEXT    NOT NULL DEFAULT 'default',
                created_by       INTEGER REFERENCES users(id),
                updated_by       INTEGER REFERENCES users(id),
                created_at       TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at       TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_decision_briefs_case "
            "ON decision_briefs(case_id)"
        ))
        conn.commit()

        # ── 6. impact_triages ─────────────────────────────────────────────
        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS impact_triages (
                id                          {pk_col(engine)},
                case_id                     INTEGER NOT NULL UNIQUE REFERENCES decision_cases(id),

                -- Computed authority level
                authority_level             TEXT,

                -- Scoring inputs (stored for traceability)
                affected_capabilities_count INTEGER DEFAULT 0,
                cascade_depth               INTEGER DEFAULT 0,
                has_regulatory_implication  INTEGER NOT NULL DEFAULT 0,
                has_budget_consequence      INTEGER NOT NULL DEFAULT 0,
                has_roadmap_impact          INTEGER NOT NULL DEFAULT 0,
                reversibility_flag          INTEGER NOT NULL DEFAULT 1,

                -- Explainability
                justification               TEXT,
                analyst_override            INTEGER NOT NULL DEFAULT 0,
                override_reason             TEXT,

                -- Audit
                tenant_id                   TEXT    NOT NULL DEFAULT 'default',
                computed_by                 INTEGER REFERENCES users(id),
                computed_at                 TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at                  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_impact_triages_case "
            "ON impact_triages(case_id)"
        ))
        conn.commit()

    return (
        "m056_decision_core: created decision_cases, causal_trees, "
        "causal_nodes, causal_edges, decision_briefs, impact_triages "
        "with all indexes — no existing tables modified"
    )
