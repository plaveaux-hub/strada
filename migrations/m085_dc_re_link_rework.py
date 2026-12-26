"""
m085_dc_re_link_rework.py
=========================
Rework of dc_re_links (the DC↔RE qualification in the IDF matrix).

The old shape forced one "contribution type" (dependency | enabler | co_owner) and one
"criticality" on every link, which mixed three different questions and made it impossible to
record a RE that creates or retires a DC (it relies on nothing). The new shape answers them
separately:

    reliance    NULL | required | helpful          (what the RE needs from the DC as it is)
    criticality NULL | critical_path | standard    (only with reliance = required)
    dc_action   NULL | creation | rescoping | evolution | decommission   (what the RE does to the DC)
    ownership   NULL | data_office | shared        (who carries the DC for this RE)

Data mapping (no row is lost, the legacy column is kept):
    dependency → reliance = required            enabler → reliance = helpful
    co_owner   → ownership = shared, reliance = NULL
    criticality: kept when reliance = required (nice_to_have → standard); NULL otherwise.

SQLite cannot drop CHECK constraints, so the table is rebuilt there. PostgreSQL is altered in place.
Idempotent: does nothing when the `reliance` column already exists.
"""
import logging

from sqlalchemy import text

from migrations._dialect import column_exists, is_sqlite, pk_col, table_exists

MIGRATION_ID = "m085_dc_re_link_rework"
DEPENDS_ON = ["m084_cleanup_orphaned_case_children"]
log = logging.getLogger("strada.migrations")

_MAP_SQL = {
    "reliance": "CASE contribution_type WHEN 'dependency' THEN 'required' WHEN 'enabler' THEN 'helpful' ELSE NULL END",
    "ownership": "CASE contribution_type WHEN 'co_owner' THEN 'shared' ELSE NULL END",
    "criticality": ("CASE WHEN contribution_type = 'dependency' THEN "
                    "CASE WHEN criticality = 'critical_path' THEN 'critical_path' ELSE 'standard' END ELSE NULL END"),
}


def run(engine) -> dict:
    with engine.connect() as conn:
        if not table_exists(conn, "dc_re_links"):
            return {"status": "skipped", "reason": "no dc_re_links table"}
        if column_exists(conn, "dc_re_links", "reliance"):
            return {"status": "skipped", "reason": "already applied"}
        if is_sqlite(engine):
            _rebuild_sqlite(conn, engine)
        else:
            _alter_postgres(conn)
        conn.commit()
        n = conn.execute(text("SELECT COUNT(*) FROM dc_re_links")).scalar()
    log.info("m085: dc_re_links reworked (%s rows)", n)
    return {"status": "ok", "rows": n}


def _rebuild_sqlite(conn, engine):
    conn.execute(text("DROP INDEX IF EXISTS ix_dc_re_links_project"))
    conn.execute(text("DROP INDEX IF EXISTS ix_dc_re_links_dc_node"))
    conn.execute(text("DROP INDEX IF EXISTS ix_dc_re_links_re_node"))
    conn.execute(text("ALTER TABLE dc_re_links RENAME TO dc_re_links_m085_old"))
    conn.execute(text(f"""
        CREATE TABLE dc_re_links (
            id                {pk_col(engine)},
            project_id        INTEGER NOT NULL REFERENCES projects(id),
            dc_node_id        TEXT    NOT NULL REFERENCES dom_nodes(id),
            re_node_id        INTEGER NOT NULL REFERENCES project_nodes(id),
            contribution_type TEXT,
            reliance          TEXT CHECK(reliance IS NULL OR reliance IN ('required', 'helpful')),
            criticality       TEXT CHECK(criticality IS NULL OR criticality IN ('critical_path', 'standard')),
            dc_action         TEXT CHECK(dc_action IS NULL OR dc_action IN
                                  ('creation', 'rescoping', 'evolution', 'decommission')),
            ownership         TEXT CHECK(ownership IS NULL OR ownership IN ('data_office', 'shared')),
            notes             TEXT,
            created_by        INTEGER REFERENCES users(id),
            created_at        TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at        TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(project_id, dc_node_id, re_node_id)
        )
    """))
    conn.execute(text(f"""
        INSERT INTO dc_re_links
            (id, project_id, dc_node_id, re_node_id, contribution_type, reliance, criticality,
             dc_action, ownership, notes, created_by, created_at, updated_at)
        SELECT id, project_id, dc_node_id, re_node_id, contribution_type,
               {_MAP_SQL['reliance']}, {_MAP_SQL['criticality']},
               dc_action, {_MAP_SQL['ownership']}, notes, created_by, created_at, updated_at
        FROM dc_re_links_m085_old
    """))
    conn.execute(text("DROP TABLE dc_re_links_m085_old"))
    conn.execute(text("CREATE INDEX IF NOT EXISTS ix_dc_re_links_project ON dc_re_links (project_id)"))
    conn.execute(text("CREATE INDEX IF NOT EXISTS ix_dc_re_links_dc_node ON dc_re_links (dc_node_id)"))
    conn.execute(text("CREATE INDEX IF NOT EXISTS ix_dc_re_links_re_node ON dc_re_links (re_node_id)"))


def _alter_postgres(conn):
    # Drop the old CHECK constraints whatever their generated names are.
    names = conn.execute(text("""
        SELECT c.conname FROM pg_constraint c JOIN pg_class t ON t.oid = c.conrelid
        WHERE t.relname = 'dc_re_links' AND c.contype = 'c'
    """)).scalars().all()
    for name in names:
        conn.execute(text(f'ALTER TABLE dc_re_links DROP CONSTRAINT "{name}"'))
    conn.execute(text("ALTER TABLE dc_re_links ADD COLUMN IF NOT EXISTS reliance TEXT"))
    conn.execute(text("ALTER TABLE dc_re_links ADD COLUMN IF NOT EXISTS ownership TEXT"))
    conn.execute(text("ALTER TABLE dc_re_links ALTER COLUMN contribution_type DROP NOT NULL"))
    conn.execute(text("ALTER TABLE dc_re_links ALTER COLUMN criticality DROP NOT NULL"))
    # criticality last: its mapping reads the old criticality and contribution_type
    conn.execute(text(f"""
        UPDATE dc_re_links SET reliance = {_MAP_SQL['reliance']}, ownership = {_MAP_SQL['ownership']},
                               criticality = {_MAP_SQL['criticality']}
    """))
    conn.execute(text("ALTER TABLE dc_re_links ADD CONSTRAINT ck_dc_re_links_reliance "
                      "CHECK (reliance IS NULL OR reliance IN ('required', 'helpful'))"))
    conn.execute(text("ALTER TABLE dc_re_links ADD CONSTRAINT ck_dc_re_links_criticality "
                      "CHECK (criticality IS NULL OR criticality IN ('critical_path', 'standard'))"))
    conn.execute(text("ALTER TABLE dc_re_links ADD CONSTRAINT ck_dc_re_links_action "
                      "CHECK (dc_action IS NULL OR dc_action IN ('creation', 'rescoping', 'evolution', 'decommission'))"))
    conn.execute(text("ALTER TABLE dc_re_links ADD CONSTRAINT ck_dc_re_links_ownership "
                      "CHECK (ownership IS NULL OR ownership IN ('data_office', 'shared'))"))
