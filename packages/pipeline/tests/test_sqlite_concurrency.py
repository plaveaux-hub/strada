"""
RISK-03 — SQLite WAL concurrency stress test.

Validates that the SQLite WAL configuration can handle concurrent reads
and writes without deadlocks or data corruption.

This test creates a temporary SQLite database (not the production one),
spawns multiple threads performing simultaneous reads and writes,
and asserts no integrity errors or deadlocks occur.

Run with: pytest -s packages/pipeline/tests/test_sqlite_concurrency.py -v
"""

import sqlite3
import threading
import tempfile
import os
import time
import pytest


@pytest.fixture
def wal_db_path():
    """Create a temporary WAL-mode SQLite database for the test."""
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
        path = f.name
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("""
        CREATE TABLE test_runs (
            id      INTEGER PRIMARY KEY AUTOINCREMENT,
            name    TEXT NOT NULL,
            value   INTEGER DEFAULT 0,
            updated_at TEXT
        )
    """)
    conn.execute("INSERT INTO test_runs (name, value) VALUES ('counter', 0)")
    conn.commit()
    conn.close()
    yield path
    os.unlink(path)


def _reader(db_path: str, results: list, idx: int, iterations: int = 20):
    """Read the counter value repeatedly."""
    errors = []
    for _ in range(iterations):
        try:
            conn = sqlite3.connect(db_path)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=5000")
            val = conn.execute("SELECT value FROM test_runs WHERE name='counter'").fetchone()
            conn.close()
        except Exception as e:
            errors.append(str(e))
        time.sleep(0.001)
    results[idx] = errors


def _writer(db_path: str, results: list, idx: int, iterations: int = 10):
    """Increment the counter atomically."""
    errors = []
    for _ in range(iterations):
        try:
            conn = sqlite3.connect(db_path)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute("UPDATE test_runs SET value = value + 1, updated_at = datetime('now') WHERE name='counter'")
            conn.commit()
            conn.close()
        except Exception as e:
            errors.append(str(e))
        time.sleep(0.002)
    results[idx] = errors


class TestSQLiteWALConcurrency:
    def test_concurrent_reads_no_errors(self, wal_db_path):
        """5 concurrent readers should never deadlock."""
        n_readers = 5
        results   = [None] * n_readers
        threads   = [
            threading.Thread(target=_reader, args=(wal_db_path, results, i))
            for i in range(n_readers)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)

        for i, errs in enumerate(results):
            assert errs is not None, f"Thread {i} did not complete"
            assert errs == [], f"Thread {i} had errors: {errs}"

    def test_concurrent_reads_and_writes_no_errors(self, wal_db_path):
        """3 readers + 2 writers — WAL should handle this without deadlocks."""
        n_readers = 3
        n_writers = 2
        results   = [None] * (n_readers + n_writers)

        threads = (
            [threading.Thread(target=_reader, args=(wal_db_path, results, i)) for i in range(n_readers)]
            + [threading.Thread(target=_writer, args=(wal_db_path, results, n_readers + j)) for j in range(n_writers)]
        )
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=15)

        for i, errs in enumerate(results):
            assert errs is not None, f"Thread {i} did not complete"
            assert errs == [], f"Thread {i} had errors: {errs}"

    def test_write_increments_are_not_lost(self, wal_db_path):
        """
        Final counter value must equal n_writers × iterations.
        If writes were lost (race condition / no WAL), this will fail.
        """
        n_writers  = 3
        iterations = 10
        results    = [None] * n_writers

        threads = [
            threading.Thread(target=_writer, args=(wal_db_path, results, i, iterations))
            for i in range(n_writers)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=20)

        # All writers must have completed without errors
        for i, errs in enumerate(results):
            assert errs is not None, f"Thread {i} did not complete"
            assert errs == [], f"Thread {i} had errors: {errs}"

        # Final counter = total increments
        conn     = sqlite3.connect(wal_db_path)
        final    = conn.execute("SELECT value FROM test_runs WHERE name='counter'").fetchone()[0]
        conn.close()
        expected = n_writers * iterations
        assert final == expected, (
            f"Expected counter={expected}, got {final}. "
            f"{expected - final} writes were lost — WAL serialization issue."
        )

    def test_wal_mode_enabled(self, wal_db_path):
        """Verify WAL mode is actually active (not rolled back to DELETE)."""
        conn  = sqlite3.connect(wal_db_path)
        mode  = conn.execute("PRAGMA journal_mode").fetchone()[0]
        conn.close()
        assert mode == "wal", f"Expected WAL mode, got: {mode}"

    def test_busy_timeout_configured(self, wal_db_path):
        """busy_timeout should be >= 5000ms to avoid premature SQLITE_BUSY errors."""
        conn    = sqlite3.connect(wal_db_path)
        timeout = conn.execute("PRAGMA busy_timeout").fetchone()[0]
        conn.close()
        assert timeout >= 5000, f"busy_timeout too low: {timeout}ms (should be >= 5000ms)"
