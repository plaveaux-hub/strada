"""
m075 — RE Stakeholder actors on ProjectNode (level=re).

Adds internal user FKs and external contact emails for
Project Manager, Architect, Business Owner, and Sponsor.
"""
from sqlalchemy import text


def upgrade(engine) -> str:
    with engine.begin() as conn:
        pairs = [
            ("re_project_manager_id",  "INTEGER"),
            ("re_architect_id",         "INTEGER"),
            ("re_business_owner_id",    "INTEGER"),
            ("re_sponsor_id",           "INTEGER"),
            ("re_external_pm_email",    "VARCHAR(200)"),
            ("re_external_arch_email",  "VARCHAR(200)"),
        ]
        from migrations._dialect import add_column
        for col, typ in pairs:
            add_column(conn, "project_nodes", col, typ)
    return "m075 upgrade: RE stakeholder actor columns added"


def downgrade(engine) -> str:
    from migrations._dialect import is_sqlite
    if is_sqlite(engine):
        return "m075 downgrade: SQLite — drop columns manually if needed"
    with engine.begin() as conn:
        for col in ("re_project_manager_id", "re_architect_id",
                    "re_business_owner_id", "re_sponsor_id",
                    "re_external_pm_email", "re_external_arch_email"):
            conn.execute(text(
                f"ALTER TABLE project_nodes DROP COLUMN IF EXISTS {col}"
            ))
    return "m075 downgrade: OK"


run = upgrade
