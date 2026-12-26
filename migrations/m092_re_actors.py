"""
m092_re_actors.py
=================
Realization actors as a table (role x person, several people per role, one primary), replacing the
four user-id columns and two external-email columns of m075. A person is a Stakeholder or a STRADA
user. Existing values are carried over once, at table creation. Idempotent.
"""
import logging

from sqlalchemy import text

from migrations._dialect import column_exists, pk_col, table_exists

MIGRATION_ID = "m092_re_actors"
DEPENDS_ON = ["m091_continuity"]
log = logging.getLogger("strada.migrations")

_ROLE_COLUMNS = (
    ("re_project_manager_id", "project_manager"),
    ("re_architect_id", "architect"),
    ("re_business_owner_id", "business_owner"),
    ("re_sponsor_id", "sponsor"),
)
_EMAIL_COLUMNS = (("re_external_pm_email", "project_manager"), ("re_external_arch_email", "architect"))


def run(engine) -> dict:
    done = []
    with engine.connect() as conn:
        if table_exists(conn, "re_actors"):
            return {"migration": MIGRATION_ID, "done": done}
        conn.execute(text(f"""
            CREATE TABLE re_actors (
                id {pk_col(engine)},
                project_id INTEGER NOT NULL REFERENCES projects(id),
                re_node_id INTEGER NOT NULL REFERENCES project_nodes(id),
                role VARCHAR(20) NOT NULL,
                party_type VARCHAR(12) NOT NULL,
                stakeholder_id INTEGER REFERENCES stakeholders(id),
                user_id INTEGER REFERENCES users(id),
                is_primary BOOLEAN NOT NULL DEFAULT {'FALSE' if engine.dialect.name == 'postgresql' else '0'},
                source VARCHAR(12) NOT NULL DEFAULT 'manual',
                created_by INTEGER REFERENCES users(id),
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )"""))
        conn.execute(text("CREATE INDEX ix_re_actors_node ON re_actors(re_node_id)"))
        conn.execute(text("CREATE INDEX ix_re_actors_project ON re_actors(project_id)"))
        conn.execute(text("CREATE UNIQUE INDEX uq_re_actor_user ON re_actors(re_node_id, role, user_id) "
                          "WHERE user_id IS NOT NULL"))
        conn.execute(text("CREATE UNIQUE INDEX uq_re_actor_stakeholder ON re_actors(re_node_id, role, stakeholder_id) "
                          "WHERE stakeholder_id IS NOT NULL"))
        done.append("re_actors")

        true = "TRUE" if engine.dialect.name == "postgresql" else "1"
        if table_exists(conn, "project_nodes"):
            for col, role in _ROLE_COLUMNS:
                if not column_exists(conn, "project_nodes", col):
                    continue
                conn.execute(text(f"""
                    INSERT INTO re_actors (project_id, re_node_id, role, party_type, user_id, is_primary, source)
                    SELECT project_id, id, '{role}', 'user', {col}, {true}, 'legacy'
                    FROM project_nodes WHERE {col} IS NOT NULL"""))
            for col, role in _EMAIL_COLUMNS:
                if not column_exists(conn, "project_nodes", col) or not table_exists(conn, "stakeholders"):
                    continue
                rows = conn.execute(text(
                    f"SELECT id, project_id, {col} FROM project_nodes WHERE {col} IS NOT NULL AND {col} <> ''")).fetchall()
                for node_id, project_id, email in rows:
                    sid = conn.execute(text(
                        "SELECT id FROM stakeholders WHERE project_id = :p AND lower(email) = lower(:e) LIMIT 1"),
                        {"p": project_id, "e": email}).scalar()
                    if sid is None:
                        conn.execute(text(
                            "INSERT INTO stakeholders (project_id, full_name, data_role, email, source, status, confidence, "
                            "tenant_id, sort_order) VALUES (:p, :n, 'Other', :e, 'manual', 'active', 1.0, 'default', 0)"),
                            {"p": project_id, "n": email, "e": email})
                        sid = conn.execute(text(
                            "SELECT id FROM stakeholders WHERE project_id = :p AND lower(email) = lower(:e) "
                            "ORDER BY id DESC LIMIT 1"), {"p": project_id, "e": email}).scalar()
                    conn.execute(text(
                        "INSERT INTO re_actors (project_id, re_node_id, role, party_type, stakeholder_id, is_primary, source) "
                        "SELECT :p, :n, :r, 'stakeholder', :s, 0, 'legacy' WHERE NOT EXISTS ("
                        "SELECT 1 FROM re_actors WHERE re_node_id = :n AND role = :r AND stakeholder_id = :s)"),
                        {"p": project_id, "n": node_id, "r": role, "s": sid})
            done.append("legacy actors carried over")
        conn.commit()
    return {"migration": MIGRATION_ID, "done": done}


upgrade = run
