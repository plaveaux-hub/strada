"""
m060_cadenced_review — DOM-DL Cadenced Governance (WP11)

Creates:
  cadenced_reviews — portfolio governance review cycles

No existing tables modified. Idempotent.
"""

from sqlalchemy import text
from sqlalchemy.engine import Engine
from migrations._dialect import pk_col


def run(engine: Engine) -> str:

    with engine.connect() as conn:

        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS cadenced_reviews (
                id                  {pk_col(engine)},
                project_id          INTEGER NOT NULL REFERENCES projects(id),

                review_label        TEXT    NOT NULL,
                frequency           TEXT    NOT NULL DEFAULT 'quarterly',
                status              TEXT    NOT NULL DEFAULT 'draft',

                period_start        TEXT,
                period_end          TEXT,
                review_date         TIMESTAMP,

                portfolio_snapshot  TEXT,
                strategic_cases     TEXT,
                executive_notes     TEXT,
                agenda_items        TEXT,
                budget_envelope     TEXT,
                reversibility_flags TEXT,

                tenant_id           TEXT NOT NULL DEFAULT 'default',
                created_by          INTEGER REFERENCES users(id),
                created_at          TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at          TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_cadenced_reviews_project "
            "ON cadenced_reviews(project_id)"
        ))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_cadenced_reviews_status "
            "ON cadenced_reviews(status)"
        ))
        conn.commit()

    return (
        "m060_cadenced_review: created cadenced_reviews with indexes "
        "— no existing tables modified"
    )


def downgrade(engine) -> str:
    """
    Rollback: drop cadenced_reviews table and its indexes.
    Safe because the table was created entirely by this migration.
    """
    with engine.connect() as conn:
        conn.execute(text("DROP INDEX IF EXISTS ix_cadenced_reviews_status"))
        conn.execute(text("DROP INDEX IF EXISTS ix_cadenced_reviews_project"))
        conn.execute(text("DROP TABLE IF EXISTS cadenced_reviews"))
        conn.commit()
    return "m060_cadenced_review: rolled back — cadenced_reviews dropped"
