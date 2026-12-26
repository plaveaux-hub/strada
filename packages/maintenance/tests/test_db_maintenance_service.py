"""db_maintenance_service: selection rules and the SQLite guard (ISO 25010 audit, REC-12)."""
from datetime import datetime
from unittest.mock import MagicMock

from packages.maintenance.services import db_maintenance_service as m


def _sqlite_session():
    db = MagicMock()
    db.bind.dialect.name = "sqlite"
    return db


def test_every_operation_is_a_noop_on_sqlite():
    db = _sqlite_session()
    for op in (m.run_analyze, m.run_reindex, m.run_cluster):
        out = op(db)
        assert out["ok"] and out["skipped"]
    assert m.run_vacuum_analyze(db)["skipped"]
    assert m.run_purge(db, dry_run=True)["skipped"]
    db.execute.assert_not_called()


def test_vacuum_selection_uses_bloat_and_keeps_core_tables():
    stats = [
        {"relname": "signals", "n_live_tup": 10, "n_dead_tup": 0},                       # core churn
        {"relname": "big_bloated", "n_live_tup": m.MIN_ROWS_FOR_VACUUM, "n_dead_tup": 1000},
        {"relname": "small_bloated", "n_live_tup": 5, "n_dead_tup": 100},                # too small
        {"relname": "clean", "n_live_tup": 10_000, "n_dead_tup": 0},
    ]
    picked = m._tables_needing_vacuum(stats)
    assert "big_bloated" in picked and "signals" in picked
    assert "small_bloated" not in picked and "clean" not in picked


def test_reindex_selection_skips_primary_keys_small_and_unused():
    big = m.REINDEX_MIN_SIZE
    idx = [
        {"indexrelname": "ix_used_big", "index_size": big, "idx_scan": 5},
        {"indexrelname": "projects_pkey", "index_size": big, "idx_scan": 5},
        {"indexrelname": "ix_small", "index_size": 1, "idx_scan": 5},
        {"indexrelname": "ix_unused", "index_size": big, "idx_scan": 0},
    ]
    assert m._indexes_to_reindex(idx) == ["ix_used_big"]


def test_formatters():
    assert m._fmt_bytes(512) == "512.0 B" and m._fmt_bytes(2048) == "2.0 KB"
    assert m._fmt_dt(None) == "Never" and m._fmt_dt(datetime(2026, 11, 29, 9, 5)) == "2026-11-29 09:05"
