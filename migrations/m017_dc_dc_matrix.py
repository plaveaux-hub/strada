"""m017 — DC-DC Matrix: dc_mappings + dc_dom_edges tables"""
import sqlalchemy as sa
from migrations._dialect import pk_col

def run(engine):
    with engine.connect() as conn:
        conn.execute(sa.text(f"""
            CREATE TABLE IF NOT EXISTS dc_mappings (
                id {pk_col(engine)},
                project_id INTEGER NOT NULL REFERENCES projects(id),
                project_node_id INTEGER REFERENCES project_nodes(id),
                bu_name VARCHAR(200),
                org_dc_name VARCHAR(500) NOT NULL,
                dom_dc_id VARCHAR(20) NOT NULL REFERENCES dom_nodes(id),
                coverage VARCHAR(20) DEFAULT 'partial',
                source VARCHAR(20) DEFAULT 'manual',
                confidence VARCHAR(10),
                notes TEXT,
                status VARCHAR(20) DEFAULT 'proposed',
                tenant_id VARCHAR(50) DEFAULT 'default',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                created_by INTEGER REFERENCES users(id)
            )
        """))
        conn.execute(sa.text(f"""
            CREATE TABLE IF NOT EXISTS dc_dom_edges (
                id {pk_col(engine)},
                source_dc_id VARCHAR(20) NOT NULL REFERENCES dom_nodes(id),
                target_dc_id VARCHAR(20) NOT NULL REFERENCES dom_nodes(id),
                relation_type VARCHAR(30) DEFAULT 'depends_on',
                weight INTEGER DEFAULT 3,
                direction VARCHAR(20) DEFAULT 'unidirectional',
                source_section VARCHAR(10) DEFAULT 'S13',
                excerpt TEXT,
                status VARCHAR(20) DEFAULT 'proposed',
                notes TEXT,
                tenant_id VARCHAR(50) DEFAULT 'default',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(source_dc_id, target_dc_id, relation_type)
            )
        """))
        conn.commit()
    return "dc_mappings + dc_dom_edges created"
