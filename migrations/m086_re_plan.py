"""
m086_re_plan.py
===============
Plan data of a Realization: ``re_plans`` (one row per RE: lifecycle, dates at a grain, baseline and
forecast, build budget, running cost, slippage tolerance) and ``re_plan_revisions`` (history).

Nothing is migrated: the legacy ``project_nodes.roadmap_*`` columns stay as they are and are only
read as a fallback by the roadmap views. Idempotent (CREATE ... only when the table is missing).
"""
import logging

from sqlalchemy import text

from migrations._dialect import pk_col, table_exists

MIGRATION_ID = "m086_re_plan"
DEPENDS_ON = ["m085_dc_re_link_rework"]
log = logging.getLogger("strada.migrations")


def run(engine) -> dict:
    created = []
    with engine.connect() as conn:
        if not table_exists(conn, "re_plans"):
            conn.execute(text(f"""
                CREATE TABLE re_plans (
                    id {pk_col(engine)},
                    project_id INTEGER NOT NULL REFERENCES projects(id),
                    re_node_id INTEGER NOT NULL UNIQUE REFERENCES project_nodes(id),
                    lifecycle VARCHAR(20) NOT NULL DEFAULT 'proposed'
                        CHECK (lifecycle IN ('proposed','approved','in_delivery','delivered','effect_verified','on_hold','cancelled')),
                    grain VARCHAR(10) CHECK (grain IS NULL OR grain IN ('month','quarter','year','strategic')),
                    baseline_start_label VARCHAR(10), baseline_end_label VARCHAR(10),
                    baseline_start DATE, baseline_end DATE,
                    forecast_start_label VARCHAR(10), forecast_end_label VARCHAR(10),
                    forecast_start DATE, forecast_end DATE,
                    currency VARCHAR(3),
                    build_budget NUMERIC(14,2), running_cost NUMERIC(14,2),
                    running_cost_years INTEGER CHECK (running_cost_years IS NULL OR running_cost_years IN (3,5)),
                    running_cost_source VARCHAR(20),
                    running_cost_note VARCHAR(300),
                    slippage_tolerance_days INTEGER,
                    approved_at TIMESTAMP, approved_by INTEGER REFERENCES users(id),
                    updated_by INTEGER REFERENCES users(id),
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """))
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_re_plans_project ON re_plans (project_id)"))
            created.append("re_plans")
        if not table_exists(conn, "re_plan_revisions"):
            conn.execute(text(f"""
                CREATE TABLE re_plan_revisions (
                    id {pk_col(engine)},
                    plan_id INTEGER NOT NULL REFERENCES re_plans(id),
                    revised_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    revised_by INTEGER REFERENCES users(id),
                    source VARCHAR(20), reason VARCHAR(300),
                    snapshot TEXT NOT NULL
                )
            """))
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_re_plan_revisions_plan ON re_plan_revisions (plan_id)"))
            created.append("re_plan_revisions")
        conn.commit()
    return {"status": "ok" if created else "skipped", "created": created}
