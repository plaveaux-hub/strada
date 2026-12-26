from migrations._dialect import table_exists as _table_exists, pk_col as _pk_col
from sqlalchemy import inspect as _sa_inspect
"""
m035_stakeholders — Unified Stakeholder model (v0.23)

Replaces:
  - data_citizenship_roles  (manual/AI citizenship matrix rows)
  - org_units WHERE type='person'  (AI-extracted signal stakeholders)

Creates:
  - stakeholders table  (canonical, all sources)

Updates:
  - citizenship_raci : role_id → stakeholder_id  (FK → stakeholders)
  - signal_stakeholder_links : org_unit_id → stakeholder_id (FK → stakeholders)

Step 7 cleans all FK dependents before deleting org_units(type='person'):
  - org_unit_relations  (source_ou_id / target_ou_id / child_ou_id / parent_ou_id)
  - org_unit_dc_links   (org_unit_id)
  - dc_accountability   (org_unit_id)
  - stakeholders        (org_unit_id → NULL)
  - org_units.parent_id (self-ref → NULL for children of persons)
"""

from sqlalchemy import text, inspect as _inspect
from sqlalchemy.engine import Engine
from migrations._dialect import pk_col


def run(engine: Engine) -> str:

    with engine.connect() as conn:

        # ── 1. Create stakeholders table ──────────────────────────────────────
        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS stakeholders (
                id             {pk_col(engine)},
                project_id     INTEGER NOT NULL REFERENCES projects(id),
                full_name      TEXT    NOT NULL,
                job_title      TEXT,
                data_role      TEXT    NOT NULL DEFAULT 'Other',
                department     TEXT,
                parent_dept    TEXT,
                org_unit_id    INTEGER REFERENCES org_units(id),
                org_path       TEXT,
                email          TEXT,
                phone          TEXT,
                linkedin_url   TEXT,
                source         TEXT    NOT NULL DEFAULT 'manual',
                external_id    TEXT,
                confidence     REAL    NOT NULL DEFAULT 1.0,
                status         TEXT    NOT NULL DEFAULT 'active',
                notes          TEXT,
                sort_order     INTEGER NOT NULL DEFAULT 0,
                tenant_id      TEXT    NOT NULL DEFAULT 'default',
                created_at     TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at     TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                created_by     INTEGER REFERENCES users(id)
            )
        """))
        conn.commit()

        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_stakeholders_project ON stakeholders(project_id)"
        ))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_stakeholders_source ON stakeholders(source)"
        ))
        conn.commit()

        # ── 2. Migrate data_citizenship_roles → stakeholders ──────────────────
        has_dcr = _table_exists(conn, "data_citizenship_roles")

        if has_dcr:
            conn.execute(text(f"""
                INSERT INTO stakeholders
                    (id, project_id, full_name, job_title, data_role,
                     department, notes, sort_order, source, created_at)
                SELECT
                    id,
                    project_id,
                    person_name,
                    job_title,
                    COALESCE(NULLIF(data_role, ''), 'Other'),
                    department,
                    notes,
                    COALESCE(sort_order, 0),
                    'manual',
                    COALESCE(CAST(created_at AS TIMESTAMP), CURRENT_TIMESTAMP)
                FROM data_citizenship_roles
            """))
            conn.commit()

        # ── 3. Migrate OrgUnit(type='person') → stakeholders ─────────────────
        conn.execute(text(f"""
            INSERT INTO stakeholders
                (project_id, full_name, job_title, data_role,
                 department, notes, source, confidence,
                 external_id, created_at)
            SELECT
                ou.project_id,
                ou.name,
                NULL,
                'Other',
                ou.territory,
                ou.notes,
                COALESCE(ou.source, 'ai'),
                0.8,
                CAST(ou.id AS TEXT),
                COALESCE(CAST(ou.created_at AS TIMESTAMP), CURRENT_TIMESTAMP)
            FROM org_units ou
            WHERE ou.type = 'person'
              AND NOT EXISTS (
                  SELECT 1 FROM stakeholders s
                  WHERE s.project_id = ou.project_id
                    AND LOWER(TRIM(s.full_name)) = LOWER(TRIM(ou.name))
              )
        """))
        conn.commit()

        # ── 4. Rebuild citizenship_raci with stakeholder_id ───────────────────
        has_raci = _table_exists(conn, "citizenship_raci")

        if has_raci:
            cols = [c["name"] for c in _inspect(conn).get_columns("citizenship_raci")]

            if "role_id" in cols:
                conn.execute(text(f"""
                    CREATE TABLE IF NOT EXISTS citizenship_raci_new (
                        id             {_pk_col(engine)},
                        stakeholder_id INTEGER NOT NULL REFERENCES stakeholders(id) ON DELETE CASCADE,
                        dc_node_id     TEXT    NOT NULL REFERENCES dom_nodes(id),
                        raci_value     TEXT    NOT NULL DEFAULT '—',
                        UNIQUE(stakeholder_id, dc_node_id)
                    )
                """))
                conn.execute(text(f"""
                    INSERT INTO citizenship_raci_new (id, stakeholder_id, dc_node_id, raci_value)
                    SELECT id, role_id, dc_node_id, raci_value
                    FROM citizenship_raci
                """))
                conn.execute(text(f"DROP TABLE citizenship_raci"))
                conn.execute(text("ALTER TABLE citizenship_raci_new RENAME TO citizenship_raci"))
                conn.execute(text(
                    "CREATE INDEX IF NOT EXISTS ix_citizenship_raci_stakeholder "
                    "ON citizenship_raci(stakeholder_id)"
                ))
                conn.execute(text(
                    "CREATE INDEX IF NOT EXISTS ix_citizenship_raci_dc "
                    "ON citizenship_raci(dc_node_id)"
                ))
                conn.commit()

        # ── 5. Rebuild signal_stakeholder_links with stakeholder_id ──────────
        has_ssl = _table_exists(conn, "signal_stakeholder_links")

        if has_ssl:
            ssl_cols = [c["name"] for c in _inspect(conn).get_columns("signal_stakeholder_links")]

            if "org_unit_id" in ssl_cols:
                conn.execute(text(f"""
                    CREATE TABLE IF NOT EXISTS signal_stakeholder_links_new (
                        id             {_pk_col(engine)},
                        project_id     INTEGER NOT NULL REFERENCES projects(id),
                        signal_id      INTEGER NOT NULL REFERENCES signals(id),
                        stakeholder_id INTEGER NOT NULL REFERENCES stakeholders(id),
                        inferred_role  TEXT,
                        confidence     REAL    NOT NULL DEFAULT 0.8,
                        source         TEXT    NOT NULL DEFAULT 'ai_extracted',
                        tenant_id      TEXT    NOT NULL DEFAULT 'default',
                        created_at     TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        UNIQUE(signal_id, stakeholder_id)
                    )
                """))
                conn.execute(text("""
                    INSERT INTO signal_stakeholder_links_new
                        (id, project_id, signal_id, stakeholder_id,
                         inferred_role, confidence, source, tenant_id, created_at)
                    SELECT
                        ssl.id,
                        ssl.project_id,
                        ssl.signal_id,
                        COALESCE(
                            (SELECT s.id FROM stakeholders s
                             WHERE s.project_id = ssl.project_id
                               AND s.external_id = CAST(ssl.org_unit_id AS TEXT)
                             LIMIT 1),
                            ssl.org_unit_id
                        ),
                        ssl.inferred_role,
                        ssl.confidence,
                        ssl.source,
                        ssl.tenant_id,
                        ssl.created_at
                    FROM signal_stakeholder_links ssl
                """))
                conn.execute(text("DROP TABLE signal_stakeholder_links"))
                conn.execute(text(
                    "ALTER TABLE signal_stakeholder_links_new "
                    "RENAME TO signal_stakeholder_links"
                ))
                conn.execute(text(
                    "CREATE INDEX IF NOT EXISTS ix_ssl_project "
                    "ON signal_stakeholder_links(project_id)"
                ))
                conn.execute(text(
                    "CREATE INDEX IF NOT EXISTS ix_ssl_signal "
                    "ON signal_stakeholder_links(signal_id)"
                ))
                conn.execute(text(
                    "CREATE INDEX IF NOT EXISTS ix_ssl_stakeholder "
                    "ON signal_stakeholder_links(stakeholder_id)"
                ))
                conn.commit()

        # ── 6. Drop old citizenship table ─────────────────────────────────────
        if has_dcr:
            conn.execute(text("DROP TABLE IF EXISTS data_citizenship_roles"))
            conn.commit()

        # ── 7. Clean FK dependents then delete OrgUnit persons ────────────────
        # 7a. org_unit_relations — remove rows involving a person OrgUnit
        for tbl_col in [
            ("org_unit_relations", "source_ou_id"),
            ("org_unit_relations", "target_ou_id"),
            ("org_unit_relations", "child_ou_id"),
            ("org_unit_relations", "parent_ou_id"),
        ]:
            tbl, col = tbl_col
            # tbl is a hardcoded literal from the list above — no injection risk
            if tbl not in _sa_inspect(conn).get_table_names():
                continue
            c_exists = [c["name"] for c in _sa_inspect(conn).get_columns(tbl)]
            if col in c_exists:
                conn.execute(text(f"""
                    DELETE FROM {tbl}
                    WHERE {col} IN (SELECT id FROM org_units WHERE type = 'person')
                """))

        # 7b. org_unit_dc_links — remove rows for person OrgUnits
        has_oudcl = _table_exists(conn, "org_unit_dc_links")
        if has_oudcl:
            conn.execute(text("""
                DELETE FROM org_unit_dc_links
                WHERE org_unit_id IN (SELECT id FROM org_units WHERE type = 'person')
            """))

        # 7c. dc_accountability — NULL or delete rows for person OrgUnits
        has_dca = "dc_accountability" in _sa_inspect(conn).get_table_names()
        if has_dca:
            dca_cols = [c["name"] for c in _sa_inspect(conn).get_columns("dc_accountability")]
            if "org_unit_id" in dca_cols:
                # Check if nullable (portable: always treat as nullable for safety)
                nullable = next(
                    (not c.get("nullable", True) for c in _sa_inspect(conn).get_columns("dc_accountability")
                     if c["name"] == "org_unit_id"),
                    True,
                )
                if nullable:
                    conn.execute(text("""
                        UPDATE dc_accountability SET org_unit_id = NULL
                        WHERE org_unit_id IN (SELECT id FROM org_units WHERE type = 'person')
                    """))
                else:
                    conn.execute(text("""
                        DELETE FROM dc_accountability
                        WHERE org_unit_id IN (SELECT id FROM org_units WHERE type = 'person')
                    """))

        # 7d. stakeholders.org_unit_id → NULL for person OrgUnits (nullable col)
        conn.execute(text("""
            UPDATE stakeholders SET org_unit_id = NULL
            WHERE org_unit_id IN (SELECT id FROM org_units WHERE type = 'person')
        """))

        # 7e. org_units.parent_id self-ref — NULL children whose parent is a person
        conn.execute(text("""
            UPDATE org_units SET parent_id = NULL
            WHERE parent_id IN (SELECT id FROM org_units WHERE type = 'person')
        """))

        conn.commit()

        # 7f. Now safe to delete
        conn.execute(text("DELETE FROM org_units WHERE type = 'person'"))
        conn.commit()

    return "stakeholders table created; data_citizenship_roles and OrgUnit/person migrated"
