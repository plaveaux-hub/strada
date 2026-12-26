"""
m089_re_followup.py
===================
Closing the loop on a Realization: ``re_plans.delivered_at`` (when the running-cost follow-up starts)
and ``re_running_cost_actuals`` (what the delivered RE really costs to run, per calendar year).
Idempotent.
"""
import logging

from sqlalchemy import text

from migrations._dialect import column_exists, pk_col, table_exists

MIGRATION_ID = "m089_re_followup"
DEPENDS_ON = ["m088_re_ai_proposals"]
log = logging.getLogger("strada.migrations")


def run(engine) -> dict:
    done = []
    with engine.connect() as conn:
        if table_exists(conn, "re_plans") and not column_exists(conn, "re_plans", "delivered_at"):
            conn.execute(text("ALTER TABLE re_plans ADD COLUMN delivered_at TIMESTAMP"))
            # a plan already delivered or verified before this migration: best available date is its last update
            conn.execute(text("UPDATE re_plans SET delivered_at = updated_at "
                              "WHERE lifecycle IN ('delivered','effect_verified') AND delivered_at IS NULL"))
            done.append("re_plans.delivered_at")
        if not table_exists(conn, "re_running_cost_actuals"):
            conn.execute(text(f"""
                CREATE TABLE re_running_cost_actuals (
                    id {pk_col(engine)},
                    project_id INTEGER NOT NULL REFERENCES projects(id),
                    re_node_id INTEGER NOT NULL REFERENCES project_nodes(id),
                    year INTEGER NOT NULL,
                    amount NUMERIC(14,2) NOT NULL,
                    note VARCHAR(300),
                    recorded_by INTEGER REFERENCES users(id),
                    recorded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    CONSTRAINT uq_re_running_cost_year UNIQUE (re_node_id, year)
                )
            """))
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_re_running_cost_project ON re_running_cost_actuals (project_id)"))
            done.append("re_running_cost_actuals")
        conn.commit()
    return {"status": "ok" if done else "skipped", "done": done}
