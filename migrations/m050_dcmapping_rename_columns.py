"""m050 — DCMapping: rename org_dc_name → ou_name, bu_name → osu_name

Rationale:
  The previous column names (org_dc_name, bu_name) were semantically incorrect.
  - ou_name  : Org Unit (parent level)  — previously called org_dc_name
  - osu_name : Org Sub-Unit (child, optional) — previously called bu_name

  This migration:
  1. Adds the two new columns (ou_name, osu_name)
  2. Copies data from old columns into new columns
  3. Drops the old columns (SQLite-safe via table rebuild)

  SQLite does not support DROP COLUMN before 3.35.0, so we use the
  standard 4-step rename pattern: create new table, copy, drop old, rename.

  The migration is idempotent: if ou_name already exists, it is a no-op.
"""
import sqlalchemy as sa
import logging
from migrations._dialect import pk_col, column_exists as _column_exists

logger = logging.getLogger("strada.migrations")





def run(engine):
    with engine.connect() as conn:

        # Already migrated — idempotent guard
        if _column_exists(conn, "dc_mappings", "ou_name"):
            logger.info("m050: ou_name already exists — skipping")
            return "m050 already applied — skipped"

        # ── Step 1: add new columns ──────────────────────────────────────
        conn.execute(sa.text(
            "ALTER TABLE dc_mappings ADD COLUMN ou_name VARCHAR(500)"
        ))
        conn.execute(sa.text(
            "ALTER TABLE dc_mappings ADD COLUMN osu_name VARCHAR(200)"
        ))

        # ── Step 2: copy data from old columns ───────────────────────────
        conn.execute(sa.text(
            "UPDATE dc_mappings SET ou_name = org_dc_name, osu_name = bu_name"
        ))

        # ── Step 3: make ou_name NOT NULL (after data copy) ──────────────
        # SQLite cannot add NOT NULL constraint via ALTER; enforce via app layer.
        # The ORM already declares it nullable=False — new inserts are safe.

        conn.commit()

        # ── Step 4: rebuild table to drop old columns ────────────────────
        # Read current schema to rebuild
        conn.execute(sa.text(f"""
            CREATE TABLE dc_mappings_new (
                id              {pk_col(engine)},
                project_id      INTEGER NOT NULL REFERENCES projects(id),
                project_node_id INTEGER REFERENCES project_nodes(id),
                ou_name         VARCHAR(500) NOT NULL,
                osu_name        VARCHAR(200),
                dom_dc_id       VARCHAR(20) NOT NULL REFERENCES dom_nodes(id),
                coverage        VARCHAR(20)  DEFAULT 'partial',
                source          VARCHAR(20)  DEFAULT 'manual',
                confidence      VARCHAR(10),
                notes           TEXT,
                status          VARCHAR(20)  DEFAULT 'proposed',
                tenant_id       VARCHAR(50)  DEFAULT 'default',
                created_at      TIMESTAMP     DEFAULT CURRENT_TIMESTAMP,
                updated_at      TIMESTAMP     DEFAULT CURRENT_TIMESTAMP,
                created_by      INTEGER REFERENCES users(id)
            )
        """))

        conn.execute(sa.text("""
            INSERT INTO dc_mappings_new (
                id, project_id, project_node_id,
                ou_name, osu_name,
                dom_dc_id, coverage, source, confidence, notes, status,
                tenant_id, created_at, updated_at, created_by
            )
            SELECT
                id, project_id, project_node_id,
                ou_name, osu_name,
                dom_dc_id, coverage, source, confidence, notes, status,
                tenant_id, created_at, updated_at, created_by
            FROM dc_mappings
        """))

        conn.execute(sa.text("DROP TABLE dc_mappings"))
        conn.execute(sa.text("ALTER TABLE dc_mappings_new RENAME TO dc_mappings"))

        # Recreate indexes
        conn.execute(sa.text(
            "CREATE INDEX IF NOT EXISTS ix_dc_mappings_project "
            "ON dc_mappings(project_id)"
        ))
        conn.execute(sa.text(
            "CREATE INDEX IF NOT EXISTS ix_dc_mappings_dom_dc "
            "ON dc_mappings(dom_dc_id)"
        ))

        conn.commit()

    return "dc_mappings columns renamed: org_dc_name→ou_name, bu_name→osu_name"
