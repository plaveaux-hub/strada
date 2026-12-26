"""
Migration: Add project_glossary_domains table.

Creates the project_glossary_domains junction table and activates
DOM for all existing projects.

Run: python -m packages.glossary.migrations.add_domains
"""

from sqlalchemy import text


def migrate(engine):
    """Run the domain activation migration."""
    with engine.begin() as conn:
        # 1. Create project_glossary_domains table
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS project_glossary_domains (
                project_id INTEGER NOT NULL REFERENCES projects(id),
                domain VARCHAR(200) NOT NULL,
                activated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                activated_by INTEGER REFERENCES users(id),
                PRIMARY KEY (project_id, domain)
            )
        """))

        # 2. Activate DOM for all existing projects
        project_ids = conn.execute(text("SELECT id FROM projects")).fetchall()
        for (pid,) in project_ids:
            existing = conn.execute(text(
                "SELECT 1 FROM project_glossary_domains WHERE project_id = :pid AND domain = 'DOM'"
            ), {"pid": pid}).fetchone()
            if not existing:
                conn.execute(text(
                    "INSERT INTO project_glossary_domains (project_id, domain) VALUES (:pid, 'DOM') ON CONFLICT DO NOTHING"
                ), {"pid": pid})

    print("✅ Project glossary domains migration complete.")


if __name__ == "__main__":
    from packages.core.database.provider import StorageProvider
    storage = StorageProvider()
    migrate(storage.get_engine())
