"""
m099_temporality.py
===================
Times of a signal (see core/temporal.py).

signals
    valid_from / valid_to  what the signal is about: an event (both equal) or a period; written
                           "YYYY", "YYYY-QN", "YYYY-HN", "YYYY-MM" or "YYYY-MM-DD"
    valid_source           stated | document_coverage | document_date | analyst
    stated_on              when it was stated: the date of the source document
    set_aside_reason/_at/_by  an undated signal the analyst set aside for good (status set_aside)
    promise_state          a planned signal whose period is over: expired_tension |
                           expired_no_effect_proposed | expired_no_effect | kept
dc_state_history
    effective_on           the day a change is true of the organisation (the validity of the
                           signals behind it), distinct from changed_at, when it was recorded
signal_tensions
    kind                   contradiction (two signals) | expired_promise (a promise and the
                           realization that depends on a DC)
    re_node_id             the realization of an expired promise
    signal_b_id            becomes nullable (an expired promise has no second signal). SQLite
                           cannot drop NOT NULL: the table is rebuilt (12-step procedure).

Backfill: every signal takes the period its document covers, else the document's date, and its
statement date from the document. Signals whose document carries no date stay undated: the
analyst dates them or sets them aside (TIF dashboard, "Undated signals").

Idempotent.
"""
import json
import logging

from sqlalchemy import text

from migrations._dialect import add_column, column_exists, is_sqlite, table_exists

MIGRATION_ID = "m099_temporality"
DEPENDS_ON = ["m098_document_producer_and_hints"]
log = logging.getLogger("strada.migrations")

_SIGNAL_COLUMNS = (
    ("valid_from", "VARCHAR(20)"), ("valid_to", "VARCHAR(20)"), ("valid_source", "VARCHAR(20)"),
    ("stated_on", "VARCHAR(20)"), ("set_aside_reason", "TEXT"), ("set_aside_at", "TIMESTAMP"),
    ("set_aside_by", "VARCHAR(200)"), ("promise_state", "VARCHAR(30)"),
)


def run(engine) -> dict:
    done = []
    with engine.begin() as conn:
        if table_exists(conn, "signals"):
            for column, ddl in _SIGNAL_COLUMNS:
                if add_column(conn, "signals", column, ddl):
                    done.append(f"signals.{column}")
        if table_exists(conn, "dc_state_history") and add_column(conn, "dc_state_history", "effective_on", "VARCHAR(10)"):
            done.append("dc_state_history.effective_on")

    with engine.connect() as conn:
        rebuild = table_exists(conn, "signal_tensions") and not column_exists(conn, "signal_tensions", "kind")
        has_signals = table_exists(conn, "signals")
    if rebuild:
        if is_sqlite(engine):
            _rebuild_tensions_sqlite(engine)
        else:
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE signal_tensions ADD COLUMN kind VARCHAR(20) DEFAULT 'contradiction'"))
                conn.execute(text("ALTER TABLE signal_tensions ADD COLUMN re_node_id INTEGER"))
                conn.execute(text("ALTER TABLE signal_tensions ALTER COLUMN signal_b_id DROP NOT NULL"))
        done.append("signal_tensions.kind/re_node_id, signal_b_id nullable")

    if has_signals:
        done.append(f"signals dated: {_backfill(engine)}")
    return {"migration": MIGRATION_ID, "done": done}


def _rebuild_tensions_sqlite(engine) -> None:
    with engine.connect() as conn:
        create_sql = conn.execute(text(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='signal_tensions'")).scalar()
        index_sql = [r[0] for r in conn.execute(text(
            "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name='signal_tensions' AND sql IS NOT NULL"))]
        cols = [r[1] for r in conn.execute(text("PRAGMA table_info(signal_tensions)"))]
    new_sql = create_sql.replace("signal_b_id INTEGER NOT NULL", "signal_b_id INTEGER", 1)
    new_sql = new_sql.replace("CREATE TABLE signal_tensions", "CREATE TABLE signal_tensions_m099_new", 1)
    new_sql = new_sql.replace('CREATE TABLE "signal_tensions"', "CREATE TABLE signal_tensions_m099_new", 1)
    added = "kind VARCHAR(20) DEFAULT 'contradiction', re_node_id INTEGER REFERENCES project_nodes (id)"
    if "PRIMARY KEY (" in new_sql:
        cut = new_sql.index("PRIMARY KEY (")
        new_sql = new_sql[:cut] + added + ", \n\t" + new_sql[cut:]
    else:
        cut = new_sql.rindex(")")
        new_sql = new_sql[:cut] + ", " + added + new_sql[cut:]
    col_list = ", ".join(cols)
    raw = engine.raw_connection()
    try:
        cur = raw.cursor()
        cur.execute("PRAGMA foreign_keys=OFF")
        cur.execute("BEGIN")
        cur.execute(new_sql)
        cur.execute(f"INSERT INTO signal_tensions_m099_new ({col_list}, kind) "
                    f"SELECT {col_list}, 'contradiction' FROM signal_tensions")
        cur.execute("DROP TABLE signal_tensions")
        cur.execute("ALTER TABLE signal_tensions_m099_new RENAME TO signal_tensions")
        for sql in index_sql:
            cur.execute(sql.replace("CREATE INDEX ", "CREATE INDEX IF NOT EXISTS ", 1))
        cur.execute("CREATE INDEX IF NOT EXISTS ix_signal_tensions_re_node ON signal_tensions (re_node_id)")
        cur.execute("COMMIT")
    except Exception:
        cur.execute("ROLLBACK")
        raise
    finally:
        raw.close()
    log.info("m099: signal_tensions rebuilt (kind, re_node_id, nullable signal_b_id)")


def _backfill(engine) -> int:
    """Signals without validity take their document's period (or date); stated_on its date."""
    from core.temporal import inherited_validity, normalize

    class _Doc:
        def __init__(self, row):
            self.document_date, self.coverage_start, self.coverage_end = row

    n = 0
    with engine.begin() as conn:
        if not table_exists(conn, "project_documents"):
            return 0
        rows = conn.execute(text(
            "SELECT s.id, s.source_document_ids, p.document_id FROM signals s "
            "LEFT JOIN document_passages p ON p.id = s.source_passage_id "
            "WHERE s.valid_from IS NULL AND s.valid_to IS NULL")).fetchall()
        docs = {}
        for sid, src_ids, passage_doc in rows:
            doc_id = passage_doc
            if doc_id is None and src_ids:
                try:
                    ids = json.loads(src_ids)
                    doc_id = ids[0] if ids else None
                except (ValueError, TypeError):
                    doc_id = None
            if doc_id is None:
                continue
            if doc_id not in docs:
                docs[doc_id] = conn.execute(text(
                    "SELECT document_date, coverage_start, coverage_end FROM project_documents WHERE id = :i"),
                    {"i": doc_id}).fetchone()
            row = docs[doc_id]
            if not row:
                continue
            doc = _Doc(row)
            vf, vt, src = inherited_validity(doc)
            stated = normalize(doc.document_date)
            if not (vf or vt or stated):
                continue
            conn.execute(text("UPDATE signals SET valid_from = :f, valid_to = :t, valid_source = :s, "
                              "stated_on = COALESCE(stated_on, :d) WHERE id = :i"),
                         {"f": vf, "t": vt, "s": src, "d": stated, "i": sid})
            n += 1 if (vf or vt) else 0
    return n


upgrade = run
