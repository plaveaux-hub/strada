"""
m044 — Membership backward compatibility: seed ProjectMember for existing STRADA admins

All existing projects receive a ProjectMember record
for each user with the 'admin' role (STRADA admin = full access).
This guarantees consistency once list_projects is filtered by membership.
"""

from sqlalchemy import text


def run(engine) -> str:
    with engine.connect() as conn:
        admins = conn.execute(
            text("SELECT id FROM users WHERE role = 'admin' AND active = true")
        ).fetchall()
        projects = conn.execute(
            text("SELECT id FROM projects")
        ).fetchall()

        inserted = 0
        for (admin_id,) in admins:
            for (project_id,) in projects:
                existing = conn.execute(text(
                    "SELECT 1 FROM project_members WHERE project_id=:p AND user_id=:u"
                ), {"p": project_id, "u": admin_id}).fetchone()
                if not existing:
                    conn.execute(text(
                        "INSERT INTO project_members (project_id, user_id, role) "
                        "VALUES (:p, :u, 'admin')"
                    ), {"p": project_id, "u": admin_id})
                    inserted += 1

        conn.commit()
    return f"m044: {inserted} ProjectMember records created for existing STRADA admins"
