"""
m040_re_subtype_dcre_link — RE semantic typing + DC→RE edge metadata + SKOS CHECK constraints

Changes:

  A. project_nodes
       + node_subtype   TEXT nullable — RE semantic type (programme | mvp | change_request | dc_initiative)
       + dc_node_id     TEXT nullable FK → dom_nodes.id — for dc_initiative RE: the targeted DC
     Backfill: existing RE nodes → node_subtype = 'programme'

  B. dc_re_links  (new table)
     Qualifies the DC→RE relationship in the IDF matrix.
     Complements (does not replace) the ProjectEdge IDF score.
       id                INTEGER PK
       project_id        FK → projects.id
       dc_node_id        TEXT FK → dom_nodes.id       (source: DOM DC)
       re_node_id        INTEGER FK → project_nodes.id (target: RE)
       contribution_type TEXT NOT NULL CHECK(dependency | enabler | co_owner)
       criticality       TEXT NOT NULL CHECK(critical_path | standard | nice_to_have)
       dc_action         TEXT nullable CHECK(creation | rescoping | decommission)
         — only relevant when the RE is a dc_initiative or when the DC itself is being acted upon
       notes             TEXT nullable — analyst free-text
       created_by        INTEGER FK → users.id nullable
       created_at        TIMESTAMP
       updated_at        TIMESTAMP
     Unique constraint: (project_id, dc_node_id, re_node_id)

  C. skos_inter_mappings
     Reconstruct with CHECK constraints on source_type and target_type.
     SQLite does not support ADD CONSTRAINT — full table rebuild required.
     Allowed values:
       source_type: dom_node | glossary_term
       target_type: dc_mapping | org_unit | free_concept

Non-destructive:
  — project_nodes additions are nullable or have safe defaults (backfill is explicit)
  — dc_re_links is new (no existing data)
  — skos_inter_mappings rebuild preserves all rows; table is project-scoped and typically sparse

Safe to run on databases with existing data.
"""

from sqlalchemy import text
from sqlalchemy.engine import Engine
from migrations._dialect import pk_col


def run(engine: Engine) -> str:
    with engine.connect() as conn:

        # ── A. project_nodes — node_subtype + dc_node_id ─────────────────────

        for stmt in [
            """
            ALTER TABLE project_nodes
            ADD COLUMN IF NOT EXISTS node_subtype TEXT
            """,
            """
            ALTER TABLE project_nodes
            ADD COLUMN IF NOT EXISTS dc_node_id TEXT
            REFERENCES dom_nodes(id)
            """,
        ]:
            try:
                conn.execute(text(stmt))
            except Exception:
                pass  # column already exists — idempotent

        # Backfill: existing RE nodes → node_subtype = 'programme'
        conn.execute(text(f"""
            UPDATE project_nodes
            SET node_subtype = 'programme'
            WHERE level = 'realization'
              AND node_subtype IS NULL
        """))

        # Index for dc_node_id lookups (RE→DC initiative tracing)
        try:
            conn.execute(text(f"""
                CREATE INDEX IF NOT EXISTS ix_project_nodes_dc_node_id
                ON project_nodes (dc_node_id)
            """))
        except Exception:
            pass

        # ── B. dc_re_links — new table ────────────────────────────────────────

        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS dc_re_links (
                id                {pk_col(engine)},
                project_id        INTEGER NOT NULL REFERENCES projects(id),
                dc_node_id        TEXT    NOT NULL REFERENCES dom_nodes(id),
                re_node_id        INTEGER NOT NULL REFERENCES project_nodes(id),

                contribution_type TEXT NOT NULL
                    CHECK(contribution_type IN ('dependency', 'enabler', 'co_owner')),
                criticality       TEXT NOT NULL
                    CHECK(criticality IN ('critical_path', 'standard', 'nice_to_have')),
                dc_action         TEXT
                    CHECK(dc_action IS NULL OR dc_action IN ('creation', 'rescoping', 'decommission')),

                notes             TEXT,
                created_by        INTEGER REFERENCES users(id),
                created_at        TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at        TIMESTAMP DEFAULT CURRENT_TIMESTAMP,

                UNIQUE(project_id, dc_node_id, re_node_id)
            )
        """))

        conn.execute(text(f"""
            CREATE INDEX IF NOT EXISTS ix_dc_re_links_project
            ON dc_re_links (project_id)
        """))
        conn.execute(text(f"""
            CREATE INDEX IF NOT EXISTS ix_dc_re_links_dc_node
            ON dc_re_links (dc_node_id)
        """))
        conn.execute(text("""
            CREATE INDEX IF NOT EXISTS ix_dc_re_links_re_node
            ON dc_re_links (re_node_id)
        """))

        # ── C. skos_inter_mappings — rebuild with CHECK constraints ───────────
        #
        # SQLite does not support ALTER TABLE ADD CONSTRAINT.
        # Strategy: rename existing table → create new table with CHECKs →
        #           copy all rows → drop old table.
        # Wrapped in SAVEPOINT for atomicity.

        conn.execute(text("SAVEPOINT m040_skos_rebuild"))
        try:
            conn.execute(text("""
                ALTER TABLE skos_inter_mappings
                RENAME TO skos_inter_mappings_m040_old
            """))

            conn.execute(text(f"""
                CREATE TABLE skos_inter_mappings (
                    id              {pk_col(engine)},
                    tenant_id       TEXT    NOT NULL DEFAULT 'default',
                    project_id      INTEGER NOT NULL REFERENCES projects(id),

                    source_type     TEXT    NOT NULL
                                    CHECK(source_type IN ('dom_node', 'glossary_term')),
                    source_id       TEXT    NOT NULL,
                    source_label    TEXT    NOT NULL,

                    target_type     TEXT    NOT NULL
                                    CHECK(target_type IN ('dc_mapping', 'org_unit', 'free_concept')),
                    target_id       TEXT    NOT NULL,
                    target_label    TEXT    NOT NULL,

                    relation_type   TEXT    NOT NULL,
                    confidence      REAL    NOT NULL,
                    ai_rationale    TEXT,

                    validated       INTEGER NOT NULL DEFAULT 0,
                    validated_by    INTEGER REFERENCES users(id),
                    validated_at    TIMESTAMP,
                    status          TEXT    NOT NULL DEFAULT 'active',

                    phase           INTEGER NOT NULL DEFAULT 1,
                    discount_factor REAL    NOT NULL DEFAULT 0.5,
                    notes           TEXT,

                    created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,

                    UNIQUE(project_id, source_type, source_id, target_type, target_id, relation_type)
                )
            """))

            conn.execute(text(f"""
                INSERT INTO skos_inter_mappings
                SELECT
                    id, tenant_id, project_id,
                    source_type, source_id, source_label,
                    target_type, target_id, target_label,
                    relation_type, confidence, ai_rationale,
                    validated, validated_by, validated_at, status,
                    phase, discount_factor, notes,
                    created_at, updated_at
                FROM skos_inter_mappings_m040_old
            """))

            conn.execute(text(f"DROP TABLE skos_inter_mappings_m040_old"))

            # Restore indexes
            conn.execute(text("""
                CREATE INDEX IF NOT EXISTS ix_skos_inter_mappings_project
                ON skos_inter_mappings (project_id)
            """))

            conn.execute(text("RELEASE SAVEPOINT m040_skos_rebuild"))

        except Exception as e:
            conn.execute(text("ROLLBACK TO SAVEPOINT m040_skos_rebuild"))
            # If skos_inter_mappings didn't exist yet (fresh DB), create it directly
            try:
                conn.execute(text(f"""
                    CREATE TABLE IF NOT EXISTS skos_inter_mappings (
                        id              {pk_col(engine)},
                        tenant_id       TEXT    NOT NULL DEFAULT 'default',
                        project_id      INTEGER NOT NULL REFERENCES projects(id),

                        source_type     TEXT    NOT NULL
                                        CHECK(source_type IN ('dom_node', 'glossary_term')),
                        source_id       TEXT    NOT NULL,
                        source_label    TEXT    NOT NULL,

                        target_type     TEXT    NOT NULL
                                        CHECK(target_type IN ('dc_mapping', 'org_unit', 'free_concept')),
                        target_id       TEXT    NOT NULL,
                        target_label    TEXT    NOT NULL,

                        relation_type   TEXT    NOT NULL,
                        confidence      REAL    NOT NULL,
                        ai_rationale    TEXT,

                        validated       INTEGER NOT NULL DEFAULT 0,
                        validated_by    INTEGER REFERENCES users(id),
                        validated_at    TIMESTAMP,
                        status          TEXT    NOT NULL DEFAULT 'active',

                        phase           INTEGER NOT NULL DEFAULT 1,
                        discount_factor REAL    NOT NULL DEFAULT 0.5,
                        notes           TEXT,

                        created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        updated_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,

                        UNIQUE(project_id, source_type, source_id, target_type, target_id, relation_type)
                    )
                """))
            except Exception:
                raise e

        conn.commit()

    return "m040 applied: RE node_subtype + dc_re_links table + skos_inter_mappings CHECK constraints"
