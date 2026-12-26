"""
m014 — Citizenship RACI redesign (v0.17)

Creates citizenship_raci junction table (role_id x dc_node_id).
Note: m035 later rebuilds this table replacing role_id with stakeholder_id.
Indexes are therefore created by m035, not here.
"""

from sqlalchemy import text, inspect as _sa_inspect
from migrations._dialect import pk_col, table_exists


def run(engine):
    pk = pk_col(engine)

    # Step 1: rebuild data_citizenship_roles without legacy raci_* columns
    with engine.begin() as conn:
        if table_exists(conn, "data_citizenship_roles"):
            existing_cols = {c["name"] for c in _sa_inspect(conn).get_columns("data_citizenship_roles")}
            legacy_cols = {"raci_governance", "raci_quality", "raci_architecture",
                           "raci_integration", "raci_analytics", "raci_security"}
            if legacy_cols & existing_cols:
                conn.execute(text(f"""
                    CREATE TABLE IF NOT EXISTS data_citizenship_roles_new (
                        id          {pk},
                        project_id  INTEGER NOT NULL REFERENCES projects(id),
                        person_name VARCHAR(200) NOT NULL,
                        job_title   VARCHAR(200),
                        data_role   VARCHAR(100) NOT NULL,
                        department  VARCHAR(200),
                        notes       TEXT,
                        sort_order  INTEGER DEFAULT 0,
                        created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    )
                """))
                conn.execute(text("""
                    INSERT INTO data_citizenship_roles_new
                        (id, project_id, person_name, job_title, data_role,
                         department, notes, sort_order, created_at)
                    SELECT id, project_id, person_name, job_title, data_role,
                           department, notes, sort_order,
                           CASE WHEN created_at IS NULL THEN CURRENT_TIMESTAMP
                                ELSE CAST(created_at AS TIMESTAMP) END
                    FROM data_citizenship_roles
                """))
                conn.execute(text("DROP TABLE data_citizenship_roles"))
                conn.execute(text(
                    "ALTER TABLE data_citizenship_roles_new "
                    "RENAME TO data_citizenship_roles"
                ))

    # Step 2: create citizenship_raci junction table
    # No indexes here — m035 rebuilds this table with stakeholder_id and creates final indexes
    with engine.begin() as conn:
        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS citizenship_raci (
                id         {pk},
                role_id    INTEGER NOT NULL REFERENCES data_citizenship_roles(id) ON DELETE CASCADE,
                dc_node_id VARCHAR(50) NOT NULL REFERENCES dom_nodes(id),
                raci_value VARCHAR(1) NOT NULL DEFAULT '-',
                UNIQUE(role_id, dc_node_id)
            )
        """))

    return "m014: citizenship_raci table created (indexes deferred to m035)"
