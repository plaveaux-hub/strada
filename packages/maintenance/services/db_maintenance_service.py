"""
packages/maintenance/services/db_maintenance_service.py

Database operational maintenance service for STRADA — PostgreSQL.

All operations are AUTO-ADAPTIVE: they introspect pg_catalog / pg_stat_*
at runtime to discover tables, indexes, and columns. No hardcoded lists.
Adding a new table or index to the schema is automatically picked up on
the next maintenance run.

SQLite guard: every public function returns a no-op result on non-PG
engines so the service is safe to import in dev/test environments.

Public API
----------
get_db_health(db)           -> dict   dashboard stats (sizes, bloat, index usage)
run_vacuum_analyze(db, ...) -> dict   VACUUM ANALYZE on high-churn tables
run_analyze(db)             -> dict   ANALYZE only (no lock, fast)
run_reindex(db)             -> dict   REINDEX CONCURRENTLY on fragmented indexes
run_cluster(db)             -> dict   CLUSTER on hot tables
run_purge(db, ...)          -> dict   DELETE aged rows from log/history tables
"""

import logging
import time
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.orm import Session

logger = logging.getLogger("strada.maintenance")

# ── Thresholds (tuneable) ─────────────────────────────────────────────────────

# Minimum dead-tuple ratio to flag a table as needing VACUUM (0–1)
BLOAT_THRESHOLD = 0.05

# Minimum row count before a table is considered for VACUUM
MIN_ROWS_FOR_VACUUM = 500

# idx_scan count at or below which an index is flagged as unused
UNUSED_IDX_SCAN_THRESHOLD = 10

# Table name suffixes that identify append-only log/history tables
LOG_TABLE_SUFFIXES = (
    "_log", "_history", "_snapshot", "_revision",
    "_calibration", "_notification",
)

# Retention in days per table (longest matching prefix wins, fallback = 365)
LOG_RETENTION_DAYS: dict = {
    "audit_log":              730,
    "shadow_prompt_log":      180,
    "signal_calibration_log": 365,
    "appsetting_log":         365,
    "db_sessions":              0,   # 0 = purge all where ts_col < NOW()
    "project_notifications":   90,   # read rows only (read_at IS NOT NULL)
    "glossary_notifications":  90,
    "dc_state_history":       730,
    "node_history":           365,
    "matrix_score_snapshots": 730,
    "sdri_snapshots":         730,
    "signal_revisions":       365,
}

# Table name prefixes to skip from VACUUM (stable reference data)
VACUUM_SKIP_PREFIXES = (
    "dom_node", "dom_section", "document_type_catalog",
    "lexicon_", "app_setting",
)

# Minimum live rows for a table to be considered for CLUSTER
CLUSTER_MIN_ROWS = 1_000

# Minimum index size (bytes) to consider for REINDEX
REINDEX_MIN_SIZE = 1_024 * 1_024   # 1 MB


# ── Guard ─────────────────────────────────────────────────────────────────────

def _is_postgres(db: Session) -> bool:
    try:
        return db.bind.dialect.name == "postgresql"
    except Exception:
        return False


def _noop(operation: str) -> dict:
    return {
        "ok": True,
        "skipped": True,
        "reason": "Not a PostgreSQL database — operation skipped (SQLite mode).",
        "operation": operation,
        "duration_ms": 0,
        "details": [],
    }


# ── Schema introspection ──────────────────────────────────────────────────────

def _get_all_tables(db: Session) -> list:
    rows = db.execute(text(
        "SELECT tablename FROM pg_tables "
        "WHERE schemaname = current_schema() ORDER BY tablename"
    )).fetchall()
    return [r[0] for r in rows]


def _get_table_stats(db: Session) -> list:
    """Read pg_stat_user_tables + size for all tables in current schema."""
    rows = db.execute(text("""
        SELECT
            s.relname,
            s.n_live_tup,
            s.n_dead_tup,
            s.last_vacuum,
            s.last_autovacuum,
            s.last_analyze,
            s.last_autoanalyze,
            s.n_mod_since_analyze,
            pg_relation_size(c.oid)       AS table_size,
            pg_total_relation_size(c.oid) AS total_size
        FROM pg_stat_user_tables s
        JOIN pg_class c ON c.relname = s.relname
        WHERE s.schemaname = current_schema()
        ORDER BY s.n_dead_tup DESC
    """)).fetchall()
    keys = ["relname", "n_live_tup", "n_dead_tup", "last_vacuum",
            "last_autovacuum", "last_analyze", "last_autoanalyze",
            "n_mod_since_analyze", "table_size", "total_size"]
    return [dict(zip(keys, r)) for r in rows]


def _get_index_stats(db: Session) -> list:
    """Read pg_stat_user_indexes + size for all indexes in current schema."""
    rows = db.execute(text("""
        SELECT
            s.relname,
            s.indexrelname,
            s.idx_scan,
            pg_relation_size(s.indexrelid) AS index_size
        FROM pg_stat_user_indexes s
        WHERE s.schemaname = current_schema()
        ORDER BY s.idx_scan ASC, index_size DESC
    """)).fetchall()
    keys = ["relname", "indexrelname", "idx_scan", "index_size"]
    return [dict(zip(keys, r)) for r in rows]


def _get_columns(db: Session, table: str) -> list:
    rows = db.execute(text(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = current_schema() AND table_name = :t "
        "ORDER BY ordinal_position"
    ), {"t": table}).fetchall()
    return [r[0] for r in rows]


# ── Heuristics ────────────────────────────────────────────────────────────────

def _tables_needing_vacuum(stats: list) -> list:
    """
    Select tables with dead-tuple bloat above BLOAT_THRESHOLD.
    Always includes a core set of known high-churn STRADA tables
    regardless of current bloat (they generate dead tuples from status UPDATEs).
    """
    core_churn = {"signals", "document_passages", "audit_log",
                  "dc_state_history", "work_annotations", "project_notifications"}
    all_names = {s["relname"] for s in stats}
    result = []

    for s in stats:
        name = s["relname"]
        if any(name.startswith(p) for p in VACUUM_SKIP_PREFIXES):
            continue
        live = s["n_live_tup"] or 0
        dead = s["n_dead_tup"] or 0
        total = live + dead
        ratio = dead / total if total > 0 else 0
        if live >= MIN_ROWS_FOR_VACUUM and ratio >= BLOAT_THRESHOLD:
            result.append(name)

    # Append core churn tables not yet in result
    for t in core_churn:
        if t in all_names and t not in result:
            result.append(t)

    return result


def _indexes_to_reindex(idx_stats: list) -> list:
    """
    Select indexes eligible for REINDEX CONCURRENTLY:
      - size > REINDEX_MIN_SIZE
      - idx_scan > 0 (actually used — worth rebuilding)
      - not a primary key (_pkey suffix)
    """
    return [
        i["indexrelname"]
        for i in idx_stats
        if not i["indexrelname"].endswith("_pkey")
        and (i["index_size"] or 0) >= REINDEX_MIN_SIZE
        and (i["idx_scan"] or 0) > 0
    ]


def _tables_for_cluster(db: Session, stats: list) -> list:
    """
    Auto-select (table, index) pairs for CLUSTER.
    For each table with > CLUSTER_MIN_ROWS rows:
      1. Prefer an index with 'project' in its name (dominant STRADA filter)
      2. Fall back to the most-used non-pkey index
    """
    idx_rows = _get_index_stats(db)
    idx_by_table: dict = {}
    for r in idx_rows:
        idx_by_table.setdefault(r["relname"], []).append(r)

    result = []
    for s in stats:
        name = s["relname"]
        if (s["n_live_tup"] or 0) < CLUSTER_MIN_ROWS:
            continue
        candidates = [
            i for i in idx_by_table.get(name, [])
            if not i["indexrelname"].endswith("_pkey")
            and (i["idx_scan"] or 0) > 0
        ]
        if not candidates:
            continue
        preferred = next(
            (i for i in candidates if "project" in i["indexrelname"]), None
        ) or max(candidates, key=lambda i: i["idx_scan"] or 0)
        result.append((name, preferred["indexrelname"]))
    return result


def _log_tables_for_purge(db: Session) -> list:
    """
    Auto-discover purgeable tables by suffix heuristic.
    For each candidate, detect the timestamp column (priority order:
    expires_at > read_at > changed_at > timestamp > created_at).
    Retention is looked up from LOG_RETENTION_DAYS (longest prefix match).
    """
    all_tables = _get_all_tables(db)
    ts_priority = ["expires_at", "read_at", "changed_at", "timestamp", "created_at"]
    result = []

    for table in all_tables:
        if not any(table.endswith(sfx) for sfx in LOG_TABLE_SUFFIXES):
            continue
        cols = _get_columns(db, table)
        ts_col = next((c for c in ts_priority if c in cols), None)
        if ts_col is None:
            continue

        # Longest-prefix match for retention
        retention = 365   # fallback
        for key in sorted(LOG_RETENTION_DAYS.keys(), key=len, reverse=True):
            if table == key or table.startswith(key):
                retention = LOG_RETENTION_DAYS[key]
                break

        result.append({
            "table":          table,
            "ts_column":      ts_col,
            "retention_days": retention,
            "read_only_filter": ts_col == "read_at",
        })
    return result


# ── Public operations ─────────────────────────────────────────────────────────

def get_db_health(db: Session) -> dict:
    """
    Read-only health snapshot for the maintenance dashboard.
    Returns table sizes, bloat ratios, unused indexes, last vacuum dates.
    """
    if not _is_postgres(db):
        return {"postgres": False, "tables": [], "indexes": [],
                "total_size": "N/A", "unused_indexes": [], "bloated_tables": []}

    stats = _get_table_stats(db)
    idx_stats = _get_index_stats(db)

    total_row = db.execute(text(
        "SELECT pg_size_pretty(pg_database_size(current_database()))"
    )).fetchone()
    total_size = total_row[0] if total_row else "N/A"

    table_rows = []
    for s in sorted(stats, key=lambda x: x["total_size"] or 0, reverse=True)[:30]:
        live = s["n_live_tup"] or 0
        dead = s["n_dead_tup"] or 0
        total = live + dead
        dead_pct = round(dead / total * 100, 1) if total > 0 else 0.0
        last_vac = s["last_autovacuum"] or s["last_vacuum"]
        last_ana = s["last_autoanalyze"] or s["last_analyze"]
        table_rows.append({
            "name":         s["relname"],
            "live_rows":    live,
            "dead_rows":    dead,
            "dead_pct":     dead_pct,
            "total_size":   _fmt_bytes(s["total_size"] or 0),
            "last_vacuum":  _fmt_dt(last_vac),
            "last_analyze": _fmt_dt(last_ana),
            "needs_vacuum": dead_pct >= BLOAT_THRESHOLD * 100,
        })

    unused = [
        {"table": i["relname"], "index": i["indexrelname"],
         "size": _fmt_bytes(i["index_size"] or 0), "scans": i["idx_scan"]}
        for i in idx_stats
        if (i["idx_scan"] or 0) <= UNUSED_IDX_SCAN_THRESHOLD
        and not i["indexrelname"].endswith("_pkey")
        and (i["index_size"] or 0) > 64 * 1024
    ]

    return {
        "postgres":       True,
        "total_size":     total_size,
        "table_count":    len(stats),
        "index_count":    len(idx_stats),
        "tables":         table_rows,
        "unused_indexes": unused,
        "bloated_tables": [t for t in table_rows if t["needs_vacuum"]],
    }


def run_analyze(db: Session) -> dict:
    """ANALYZE all tables — no lock, refreshes planner statistics."""
    if not _is_postgres(db):
        return _noop("analyze")

    t0 = time.monotonic()
    tables = _get_all_tables(db)
    done, errors = [], []

    for table in tables:
        try:
            db.execute(text(f"ANALYZE {table}"))
            db.commit()
            done.append(table)
        except Exception as exc:
            db.rollback()
            errors.append({"table": table, "error": str(exc)})
            logger.warning("ANALYZE failed on %s: %s", table, exc)

    ms = _ms(t0)
    logger.info("ANALYZE: %d tables in %d ms", len(done), ms)
    return {"ok": not errors, "operation": "analyze",
            "tables_processed": len(done), "errors": errors,
            "duration_ms": ms, "details": done}


def run_vacuum_analyze(db: Session, full: bool = False) -> dict:
    """
    VACUUM [FULL] ANALYZE on bloated tables (auto-selected by pg_stat).
    full=True requires an exclusive lock — use in maintenance windows only.
    """
    if not _is_postgres(db):
        return _noop("vacuum_analyze")

    t0 = time.monotonic()
    stats = _get_table_stats(db)
    targets = _tables_needing_vacuum(stats)
    mode = "VACUUM FULL ANALYZE" if full else "VACUUM ANALYZE"
    done, errors = [], []

    for table in targets:
        try:
            # VACUUM must run outside a transaction block
            raw = db.connection()
            raw.execute(text("COMMIT"))
            raw.execute(text(f"{mode} {table}"))
            done.append(table)
        except Exception as exc:
            logger.warning("%s failed on %s: %s", mode, table, exc)
            errors.append({"table": table, "error": str(exc)})
        finally:
            try:
                db.rollback()
            except Exception as _exc:  # noqa: silent — intentional fallback
                logging.getLogger(__name__).debug("ignored: %s", _exc)
    ms = _ms(t0)
    logger.info("%s: %d/%d tables in %d ms", mode, len(done), len(targets), ms)
    return {"ok": not errors, "operation": "vacuum_full" if full else "vacuum",
            "tables_targeted": targets, "tables_processed": len(done),
            "errors": errors, "duration_ms": ms, "details": done}


def run_reindex(db: Session) -> dict:
    """
    REINDEX CONCURRENTLY on all eligible indexes (auto-selected by size + usage).
    Non-blocking — does not lock reads or writes.
    """
    if not _is_postgres(db):
        return _noop("reindex")

    t0 = time.monotonic()
    idx_stats = _get_index_stats(db)
    targets = _indexes_to_reindex(idx_stats)
    done, errors = [], []

    for idx_name in targets:
        try:
            raw = db.connection()
            raw.execute(text("COMMIT"))
            raw.execute(text(f"REINDEX INDEX CONCURRENTLY {idx_name}"))
            done.append(idx_name)
        except Exception as exc:
            logger.warning("REINDEX failed on %s: %s", idx_name, exc)
            errors.append({"index": idx_name, "error": str(exc)})
        finally:
            try:
                db.rollback()
            except Exception as _exc:  # noqa: silent — intentional fallback
                logging.getLogger(__name__).debug("ignored: %s", _exc)
    ms = _ms(t0)
    logger.info("REINDEX: %d/%d indexes in %d ms", len(done), len(targets), ms)
    return {"ok": not errors, "operation": "reindex",
            "indexes_targeted": targets, "indexes_processed": len(done),
            "errors": errors, "duration_ms": ms, "details": done}


def run_cluster(db: Session) -> dict:
    """
    CLUSTER hot tables by their natural access index (auto-selected).
    Requires exclusive lock — run in a maintenance window.
    """
    if not _is_postgres(db):
        return _noop("cluster")

    t0 = time.monotonic()
    stats = _get_table_stats(db)
    targets = _tables_for_cluster(db, stats)
    done, errors = [], []

    for table, index in targets:
        try:
            raw = db.connection()
            raw.execute(text("COMMIT"))
            raw.execute(text(f"CLUSTER {table} USING {index}"))
            done.append({"table": table, "index": index})
        except Exception as exc:
            logger.warning("CLUSTER failed on %s: %s", table, exc)
            errors.append({"table": table, "index": index, "error": str(exc)})
        finally:
            try:
                db.rollback()
            except Exception as _exc:  # noqa: silent — intentional fallback
                logging.getLogger(__name__).debug("ignored: %s", _exc)
    ms = _ms(t0)
    logger.info("CLUSTER: %d/%d tables in %d ms", len(done), len(targets), ms)
    return {"ok": not errors, "operation": "cluster",
            "tables_targeted": [t for t, _ in targets],
            "tables_processed": len(done),
            "errors": errors, "duration_ms": ms, "details": done}


def run_purge(db: Session, dry_run: bool = False) -> dict:
    """
    Delete aged rows from auto-discovered log/history tables.
    dry_run=True: count only — no DELETE executed.
    """
    if not _is_postgres(db):
        return _noop("purge")

    t0 = time.monotonic()
    tables = _log_tables_for_purge(db)
    details, errors = [], []
    total_eligible = 0

    for t in tables:
        table, ts_col = t["table"], t["ts_column"]
        retention, read_only = t["retention_days"], t["read_only_filter"]

        try:
            cutoff = "NOW()" if retention == 0 else f"NOW() - INTERVAL '{retention} days'"
            extra  = f"AND {ts_col} IS NOT NULL" if read_only else ""
            where  = f"{ts_col} < {cutoff} {extra}"

            count = db.execute(text(f"SELECT COUNT(*) FROM {table} WHERE {where}")).scalar() or 0

            if not dry_run and count > 0:
                db.execute(text(f"DELETE FROM {table} WHERE {where}"))
                db.commit()

            total_eligible += count
            details.append({
                "table":          table,
                "ts_column":      ts_col,
                "retention_days": retention,
                "rows_eligible":  count,
                "rows_deleted":   count if not dry_run else 0,
                "dry_run":        dry_run,
            })
        except Exception as exc:
            db.rollback()
            logger.warning("PURGE failed on %s: %s", table, exc)
            errors.append({"table": table, "error": str(exc)})

    ms = _ms(t0)
    mode = "DRY RUN" if dry_run else "EXECUTED"
    logger.info("PURGE %s: %d rows / %d tables in %d ms",
                mode, total_eligible, len(details), ms)
    return {
        "ok": not errors,
        "operation": "purge",
        "dry_run": dry_run,
        "tables_processed": len(details),
        "total_rows_eligible": total_eligible,
        "total_rows_deleted": total_eligible if not dry_run else 0,
        "errors": errors,
        "duration_ms": ms,
        "details": details,
    }


# ── Helpers ───────────────────────────────────────────────────────────────────

def _ms(t0: float) -> int:
    return int((time.monotonic() - t0) * 1000)


def _fmt_bytes(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def _fmt_dt(dt) -> str:
    if dt is None:
        return "Never"
    if isinstance(dt, datetime):
        return dt.strftime("%Y-%m-%d %H:%M")
    return str(dt)
