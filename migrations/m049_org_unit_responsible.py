"""m049 — OrgUnit: add responsible_name column

Stores the name of the unit's responsible person as a dedicated column,
separate from the free-text notes field.  Used by the 'From org units'
feature to pre-populate Data Citizens in the citizenship matrix.
"""
import sqlalchemy as sa


def run(engine):
    from sqlalchemy import inspect as _insp
    real_engine = engine.get_engine() if hasattr(engine, 'get_engine') else engine
    with real_engine.connect() as conn:
        existing = [c["name"] for c in _insp(conn).get_columns("org_units")]
        if "responsible_name" not in existing:
            conn.execute(sa.text("ALTER TABLE org_units ADD COLUMN responsible_name VARCHAR(300)"))
            conn.commit()
            return "org_units.responsible_name added"
        return "org_units.responsible_name already present — skipped"
