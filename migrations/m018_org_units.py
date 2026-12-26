"""m018 — Organisational Units: org_units + org_unit_relations + org_unit_dc_links"""
import sqlalchemy as sa
from migrations._dialect import pk_col

def run(engine):
    with engine.connect() as conn:
        conn.execute(sa.text(f"""
            CREATE TABLE IF NOT EXISTS org_units (
                id {pk_col(engine)},
                project_id INTEGER NOT NULL REFERENCES projects(id),
                name VARCHAR(300) NOT NULL,
                type VARCHAR(50) DEFAULT 'custom',
                territory VARCHAR(200),
                description TEXT,
                parent_id INTEGER REFERENCES org_units(id),
                valid_from VARCHAR(10),
                valid_to VARCHAR(10),
                source VARCHAR(20) DEFAULT 'manual',
                status VARCHAR(20) DEFAULT 'active',
                notes TEXT,
                tenant_id VARCHAR(50) DEFAULT 'default',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                created_by INTEGER REFERENCES users(id)
            )
        """))
        conn.execute(sa.text(f"""
            CREATE TABLE IF NOT EXISTS org_unit_relations (
                id {pk_col(engine)},
                project_id INTEGER NOT NULL REFERENCES projects(id),
                child_ou_id INTEGER NOT NULL REFERENCES org_units(id),
                parent_ou_id INTEGER NOT NULL REFERENCES org_units(id),
                valid_from VARCHAR(10),
                valid_to VARCHAR(10),
                change_type VARCHAR(30) DEFAULT 'created',
                change_reason TEXT,
                signal_id INTEGER REFERENCES signals(id),
                tenant_id VARCHAR(50) DEFAULT 'default',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """))
        conn.execute(sa.text(f"""
            CREATE TABLE IF NOT EXISTS org_unit_dc_links (
                id {pk_col(engine)},
                project_id INTEGER NOT NULL REFERENCES projects(id),
                org_unit_id INTEGER NOT NULL REFERENCES org_units(id),
                dom_dc_id VARCHAR(20) NOT NULL REFERENCES dom_nodes(id),
                dc_mapping_id INTEGER REFERENCES dc_mappings(id),
                raci_role VARCHAR(5) NOT NULL,
                valid_from VARCHAR(10),
                valid_to VARCHAR(10),
                notes TEXT,
                source VARCHAR(20) DEFAULT 'manual',
                tenant_id VARCHAR(50) DEFAULT 'default',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(project_id, org_unit_id, dom_dc_id, raci_role)
            )
        """))
        conn.commit()
    return "org_units + org_unit_relations + org_unit_dc_links created"
