"""
migrations/_dialect.py — Database dialect helpers for STRADA migrations.

Provides portable versions of SQLite-specific patterns so migrations
work identically on both SQLite (development) and PostgreSQL (production).

Usage in migrations:
    from migrations._dialect import (
        column_exists, table_exists,
        pk_col, serial_col, is_sqlite,
    )
"""

from sqlalchemy import text, inspect as sa_inspect


def is_sqlite(engine) -> bool:
    """Return True if the engine is connected to SQLite."""
    return engine.dialect.name == "sqlite"


def is_postgres(engine) -> bool:
    """Return True if the engine is connected to PostgreSQL."""
    return engine.dialect.name == "postgresql"


def column_exists(conn_or_engine, table: str, column: str) -> bool:
    """
    Check whether a column exists in a table.

    Works on both SQLite (via PRAGMA table_info) and PostgreSQL
    (via information_schema).

    Args:
        conn_or_engine: A SQLAlchemy connection or engine.
        table: Table name.
        column: Column name.

    Returns:
        True if the column exists, False otherwise.
    """
    # Get engine dialect
    dialect = getattr(conn_or_engine, 'dialect', None)
    if dialect is None:
        # It's a connection — get the engine from its context
        try:
            dialect = conn_or_engine.engine.dialect
        except AttributeError:
            dialect = None

    dialect_name = getattr(dialect, 'name', 'sqlite')

    if dialect_name == 'sqlite':
        result = conn_or_engine.execute(text(f"PRAGMA table_info({table})"))
        return any(row[1] == column for row in result)
    else:
        # PostgreSQL / standard SQL
        result = conn_or_engine.execute(text("""
            SELECT COUNT(*) FROM information_schema.columns
            WHERE table_name = :table AND column_name = :column
        """), {"table": table, "column": column})
        return result.scalar() > 0


def table_exists(conn_or_engine, table: str) -> bool:
    """
    Check whether a table exists.

    Works on SQLite (sqlite_master) and PostgreSQL (information_schema).
    """
    dialect_name = _get_dialect_name(conn_or_engine)

    if dialect_name == 'sqlite':
        result = conn_or_engine.execute(text(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name=:t"
        ), {"t": table})
        return result.scalar() > 0
    else:
        result = conn_or_engine.execute(text("""
            SELECT COUNT(*) FROM information_schema.tables
            WHERE table_name = :t AND table_schema = current_schema()
        """), {"t": table})
        return result.scalar() > 0


def pk_col(engine_or_dialect_name) -> str:
    """
    Return the correct PRIMARY KEY auto-increment syntax for the current dialect.

    SQLite:     INTEGER PRIMARY KEY AUTOINCREMENT
    PostgreSQL: SERIAL PRIMARY KEY

    Args:
        engine_or_dialect_name: A SQLAlchemy engine, or the string 'sqlite'/'postgresql'.

    Returns:
        The correct SQL fragment for a primary key column definition.

    Usage:
        conn.execute(text(f"CREATE TABLE foo (id {pk_col(engine)}, name TEXT)"))
    """
    name = _get_dialect_name(engine_or_dialect_name)
    if name == 'sqlite':
        return "INTEGER PRIMARY KEY AUTOINCREMENT"
    else:
        return "SERIAL PRIMARY KEY"


def bigpk_col(engine_or_dialect_name) -> str:
    """Like pk_col() but for BIGINT keys."""
    name = _get_dialect_name(engine_or_dialect_name)
    if name == 'sqlite':
        return "INTEGER PRIMARY KEY AUTOINCREMENT"
    else:
        return "BIGSERIAL PRIMARY KEY"


def _get_dialect_name(obj) -> str:
    """Extract dialect name from engine, connection, or string."""
    if isinstance(obj, str):
        return obj
    dialect = getattr(obj, 'dialect', None)
    if dialect:
        return dialect.name
    # Connection object
    try:
        return obj.engine.dialect.name
    except AttributeError:
        return 'sqlite'


def table_names(conn_or_engine) -> set:
    """Names of the tables of the current schema, on any dialect."""
    return set(sa_inspect(conn_or_engine).get_table_names())


def add_column(conn, table: str, column: str, ddl_type: str) -> bool:
    """Add a column unless the table is missing or the column is already there. Returns True if added."""
    if not table_exists(conn, table) or column_exists(conn, table, column):
        return False
    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl_type}"))
    return True
