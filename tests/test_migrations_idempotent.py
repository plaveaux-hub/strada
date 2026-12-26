"""Invariant 6: every migration runs on SQLite and can be run again without failing."""
from sqlalchemy import create_engine, text

from core.models import Base
from migrations.runner import run_all_migrations


def _engine(tmp_path, name):
    return create_engine(f"sqlite:///{tmp_path / name}")


def test_all_migrations_pass_on_a_current_schema_and_are_rerunnable(tmp_path):
    engine = _engine(tmp_path, "current.db")
    Base.metadata.create_all(engine)
    first = run_all_migrations(engine)
    assert first["failed"] == [], first["failed"]
    with engine.begin() as conn:                      # forget history: every migration must tolerate a second run
        conn.execute(text("DELETE FROM _migration_history"))
    second = run_all_migrations(engine)
    assert second["failed"] == [], second["failed"]


def test_no_migration_uses_postgres_only_sql_unguarded():
    import pathlib
    import re
    offenders = []
    for path in sorted(pathlib.Path("migrations").glob("m*.py")):
        src = path.read_text(encoding="utf-8")
        if "pg_tables" in src or re.search(r"\w::[A-Z]+\b", src):
            offenders.append(path.name)
    assert offenders == []
