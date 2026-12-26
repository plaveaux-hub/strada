"""
m121_native_targets.py
======================
Native DCs carry their own state and realization links (V75-2, SPEC-native-dc-review §2b, option (b) decided
on 14 December 2026).

1. `dc_state_indicators`, `dc_state_history` and `dc_re_links` gain `native_id` (FK `dc_natives`), and their
   anchor column (`dc_anchor_id`, `dc_node_id`) becomes nullable: a row targets either an anchor or a native.
   On the state and link tables a CHECK enforces exactly one of the two; the history keeps its rows when a native
   is deleted (`ON DELETE SET NULL`, no check). Partial unique indexes give native rows the same uniqueness as
   anchor rows.
2. `dc_mappings` gains `perimeter` (free text: which part of the anchor the native covers, not a weight) and
   `covers_people` / `covers_process` / `covers_system` / `covers_data` (coverage share = 25 % per covered
   component). A `full` mapping is back-filled with the four components; a `partial` one is left unknown (NULL)
   for the analyst to review: no component can be guessed.
3. The levels of `dc_native_levels` are copied into `dc_state_indicators` rows of the native (ppsd, one row per
   component: current level, and the What-If target as the commitment level). `dc_native_levels` is kept, no
   longer written, for rollback and old backups.

SQLite cannot drop NOT NULL: the three tables are rebuilt there from their live DDL (every column, CHECK and index
kept), foreign keys off during the rebuild. PostgreSQL is altered in place. Idempotent.
"""
import logging
import re

from sqlalchemy import text

from migrations._dialect import add_column, column_exists, is_sqlite, table_exists

MIGRATION_ID = "m121_native_targets"
DEPENDS_ON = ["m120_ingestion_events"]
log = logging.getLogger("strada.migrations")

# table → (anchor column, ON DELETE for native_id, with the exactly-one CHECK)
TABLES = {
    "dc_state_indicators": ("dc_anchor_id", "CASCADE", True),
    "dc_re_links":         ("dc_node_id", "CASCADE", True),
    "dc_state_history":    ("dc_anchor_id", "SET NULL", False),
}
UNIQUE_NATIVE = {
    "dc_state_indicators": ("uq_dc_state_native_dim", "project_id, native_id, dimension, ppsd_sub"),
    "dc_re_links":         ("uq_dc_re_links_native", "project_id, native_id, re_node_id"),
    "dc_state_history":    ("uq_dc_state_history_native_ver", "project_id, native_id, dimension, ppsd_sub, version"),
}
COVERS = ("covers_people", "covers_process", "covers_system", "covers_data")


def _check(anchor: str) -> str:
    return f"(({anchor} IS NULL AND native_id IS NOT NULL) OR ({anchor} IS NOT NULL AND native_id IS NULL))"


def rewrite_ddl(ddl: str, table: str, new_name: str, anchor: str, on_delete: str, with_check: bool) -> str:
    """The live CREATE TABLE of ``table``, renamed, with ``anchor`` nullable and the native column added."""
    out = re.sub(rf'CREATE TABLE\s+"?{table}"?', f'CREATE TABLE "{new_name}"', ddl, count=1)
    out, n = re.subn(rf'(\b{anchor}\b\s+[A-Za-z]+(?:\s*\(\s*\d+\s*\))?)\s+NOT NULL', r"\1", out, count=1)
    if n != 1:
        raise RuntimeError(f"m121: could not find the NOT NULL of {table}.{anchor}")
    # the new column goes just before the anchor column (column definitions precede table constraints)
    out, n = re.subn(rf'(\b{anchor}\b\s+[A-Za-z]+)',
                     rf"native_id INTEGER REFERENCES dc_natives(id) ON DELETE {on_delete},\n\t\1", out, count=1)
    if n != 1:
        raise RuntimeError(f"m121: could not place native_id in {table}")
    if with_check:
        end = out.rstrip().rfind(")")
        out = out[:end].rstrip() + f",\n\tCONSTRAINT ck_{table}_target CHECK {_check(anchor)}\n)"
    return out


def _rebuild_sqlite(conn, table: str, anchor: str, on_delete: str, with_check: bool) -> None:
    ddl = conn.execute(text("SELECT sql FROM sqlite_master WHERE type='table' AND name=:t"), {"t": table}).scalar()
    indexes = [r[0] for r in conn.execute(text(
        "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name=:t AND sql IS NOT NULL"), {"t": table})]
    cols = [r[1] for r in conn.execute(text(f'PRAGMA table_info("{table}")'))]
    tmp = f"{table}_m121_new"
    conn.execute(text(f'DROP TABLE IF EXISTS "{tmp}"'))
    conn.execute(text(rewrite_ddl(ddl, table, tmp, anchor, on_delete, with_check)))
    col_list = ", ".join(f'"{c}"' for c in cols)
    conn.execute(text(f'INSERT INTO "{tmp}" ({col_list}) SELECT {col_list} FROM "{table}"'))
    conn.execute(text(f'DROP TABLE "{table}"'))
    conn.execute(text(f'ALTER TABLE "{tmp}" RENAME TO "{table}"'))
    for sql in indexes:
        conn.execute(text(sql))


def _alter_postgres(conn, table: str, anchor: str, on_delete: str, with_check: bool) -> None:
    conn.execute(text(f"ALTER TABLE {table} ALTER COLUMN {anchor} DROP NOT NULL"))
    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS native_id INTEGER "
                      f"REFERENCES dc_natives(id) ON DELETE {on_delete}"))
    if with_check:
        conn.execute(text(f"ALTER TABLE {table} ADD CONSTRAINT ck_{table}_target CHECK {_check(anchor)}"))


def _migrate_native_levels(conn) -> int:
    """One ppsd state row per (native, component) that has a level and no state row yet."""
    from core.models.citizenship.dc_state import commitment_status_for
    if not table_exists(conn, "dc_native_levels"):
        return 0
    rows = conn.execute(text(
        "SELECT n.project_id, l.native_id, l.dimension, l.current_level, l.current_note, l.target_level, "
        "l.target_note, l.updated_by, l.updated_at FROM dc_native_levels l JOIN dc_natives n ON n.id = l.native_id "
        "WHERE NOT EXISTS (SELECT 1 FROM dc_state_indicators s WHERE s.native_id = l.native_id "
        "AND s.dimension = 'ppsd' AND s.ppsd_sub = l.dimension)")).fetchall()
    for r in rows:
        conn.execute(text(
            "INSERT INTO dc_state_indicators (project_id, dc_anchor_id, native_id, dimension, ppsd_sub, "
            "current_value, current_level, current_note, commitment_level, commitment_note, tenant_id, "
            "updated_by, updated_at, created_at) VALUES (:p, NULL, :n, 'ppsd', :d, :v, :cl, :cn, :tl, :tn, "
            "'default', :u, :ua, :ua)"),
            {"p": r[0], "n": r[1], "d": r[2], "v": commitment_status_for(r[3], r[5]), "cl": r[3], "cn": r[4],
             "tl": r[5], "tn": r[6], "u": r[7], "ua": r[8]})
    return len(rows)


def _mappings(conn) -> list:
    done = []
    if not table_exists(conn, "dc_mappings"):
        return done
    if add_column(conn, "dc_mappings", "perimeter", "TEXT"):
        done.append("dc_mappings.perimeter")
    fresh = [c for c in COVERS if add_column(conn, "dc_mappings", c, "BOOLEAN")]
    if fresh:
        done.append("dc_mappings.covers_*")
        sets = ", ".join(f"{c} = :t" for c in COVERS)
        conn.execute(text(f"UPDATE dc_mappings SET {sets} WHERE coverage = 'full'"), {"t": True})
    return done


def run(engine) -> dict:
    done = []
    sqlite = is_sqlite(engine)
    with engine.connect() as conn:
        if not table_exists(conn, "dc_natives"):
            return {"migration": MIGRATION_ID, "status": "skipped", "reason": "no dc_natives table"}
        if sqlite:
            conn.exec_driver_sql("PRAGMA foreign_keys=OFF")     # the old tables are dropped during the rebuild
        try:
            for table, (anchor, on_delete, with_check) in TABLES.items():
                if not table_exists(conn, table) or column_exists(conn, table, "native_id"):
                    continue
                (_rebuild_sqlite if sqlite else _alter_postgres)(conn, table, anchor, on_delete, with_check)
                done.append(table)
            for table, (name, cols) in UNIQUE_NATIVE.items():
                if table_exists(conn, table):
                    conn.execute(text(f"CREATE UNIQUE INDEX IF NOT EXISTS {name} ON {table} ({cols}) "
                                      "WHERE native_id IS NOT NULL"))
            for table in TABLES:
                if table_exists(conn, table):
                    conn.execute(text(f"CREATE INDEX IF NOT EXISTS ix_{table}_native_id ON {table} (native_id)"))
            done += _mappings(conn)
            n = _migrate_native_levels(conn)
            if n:
                done.append(f"native levels copied: {n}")
            conn.commit()
        finally:
            if sqlite:
                conn.exec_driver_sql("PRAGMA foreign_keys=ON")
    log.info("m121: %s", done or "nothing to do")
    return {"migration": MIGRATION_ID, "done": done}


upgrade = run
