"""
m091_continuity.py
==================
Doctrine-continuity objects: operating-model epochs, legacy (sediment) items, framework registry
and coverage, ExCom decisions, and the CDO flag on project members. Idempotent.
"""
import logging

from sqlalchemy import text

from migrations._dialect import column_exists, pk_col, table_exists

MIGRATION_ID = "m091_continuity"
DEPENDS_ON = ["m090_run_l2_3_sections"]
log = logging.getLogger("strada.migrations")


def run(engine) -> dict:
    done = []
    with engine.connect() as conn:
        if table_exists(conn, "project_members") and not column_exists(conn, "project_members", "is_cdo"):
            conn.execute(text("ALTER TABLE project_members ADD COLUMN is_cdo BOOLEAN NOT NULL DEFAULT FALSE"
                              if engine.dialect.name == "postgresql" else
                              "ALTER TABLE project_members ADD COLUMN is_cdo BOOLEAN NOT NULL DEFAULT 0"))
            done.append("project_members.is_cdo")

        if not table_exists(conn, "operating_model_epochs"):
            conn.execute(text(f"""
                CREATE TABLE operating_model_epochs (
                    id {pk_col(engine)},
                    project_id INTEGER NOT NULL REFERENCES projects(id),
                    mode_observed VARCHAR(20) NOT NULL,
                    mode_target VARCHAR(20),
                    started_on DATE NOT NULL,
                    ended_on DATE,
                    rupture_trigger VARCHAR(30),
                    label VARCHAR(200),
                    notes TEXT,
                    created_by INTEGER REFERENCES users(id),
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )"""))
            conn.execute(text("CREATE INDEX ix_ome_project ON operating_model_epochs(project_id)"))
            done.append("operating_model_epochs")

        if not table_exists(conn, "legacy_items"):
            conn.execute(text(f"""
                CREATE TABLE legacy_items (
                    id {pk_col(engine)},
                    project_id INTEGER NOT NULL REFERENCES projects(id),
                    epoch_id INTEGER REFERENCES operating_model_epochs(id),
                    dc_anchor_id VARCHAR(20) REFERENCES dom_nodes(id),
                    kind VARCHAR(20) NOT NULL,
                    label VARCHAR(300) NOT NULL,
                    status VARCHAR(20) NOT NULL DEFAULT 'kept',
                    annual_cost NUMERIC(14,2),
                    decision_case_id INTEGER REFERENCES decision_cases(id),
                    decided_on DATE,
                    notes TEXT,
                    created_by INTEGER REFERENCES users(id),
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )"""))
            conn.execute(text("CREATE INDEX ix_legacy_project ON legacy_items(project_id)"))
            conn.execute(text("CREATE INDEX ix_legacy_dc ON legacy_items(dc_anchor_id)"))
            done.append("legacy_items")

        if not table_exists(conn, "frameworks"):
            conn.execute(text(f"""
                CREATE TABLE frameworks (
                    id {pk_col(engine)},
                    project_id INTEGER NOT NULL REFERENCES projects(id),
                    name VARCHAR(200) NOT NULL,
                    version VARCHAR(50),
                    description TEXT,
                    created_by INTEGER REFERENCES users(id),
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    CONSTRAINT uq_framework_project_name UNIQUE (project_id, name)
                )"""))
            done.append("frameworks")

        if not table_exists(conn, "framework_coverages"):
            conn.execute(text(f"""
                CREATE TABLE framework_coverages (
                    id {pk_col(engine)},
                    framework_id INTEGER NOT NULL REFERENCES frameworks(id),
                    dc_anchor_id VARCHAR(20) NOT NULL REFERENCES dom_nodes(id),
                    rating VARCHAR(20) NOT NULL,
                    rationale TEXT,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    CONSTRAINT uq_framework_coverage UNIQUE (framework_id, dc_anchor_id)
                )"""))
            done.append("framework_coverages")

        if not table_exists(conn, "excom_decisions"):
            conn.execute(text(f"""
                CREATE TABLE excom_decisions (
                    id {pk_col(engine)},
                    project_id INTEGER NOT NULL REFERENCES projects(id),
                    case_id INTEGER NOT NULL REFERENCES decision_cases(id),
                    outcome VARCHAR(20) NOT NULL,
                    decided_by VARCHAR(300) NOT NULL,
                    decided_on DATE NOT NULL,
                    rationale TEXT,
                    reference VARCHAR(300),
                    recorded_by INTEGER REFERENCES users(id),
                    recorded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )"""))
            conn.execute(text("CREATE INDEX ix_excom_case ON excom_decisions(case_id)"))
            done.append("excom_decisions")
        conn.commit()
    return {"created": done}
