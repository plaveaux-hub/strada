from sqlalchemy import inspect as _inspect
"""
m021_user_language.py — Add language / default_language columns to users table.

Adds:
  - language         VARCHAR(5) DEFAULT 'en'  — UI language (en, fr)
  - default_language VARCHAR(5) DEFAULT 'en'  — glossary language (ISO 639-1)

Idempotent: checks existing columns before each ALTER TABLE.
"""

from sqlalchemy import text


def run(engine):
    added = []
    with engine.connect() as conn:
        cols = [
            c["name"] for c in _inspect(conn).get_columns("users")
        ]
        if "language" not in cols:
            conn.execute(text(
                "ALTER TABLE users ADD COLUMN language VARCHAR(5) DEFAULT 'en'"
            ))
            added.append("language")
        if "default_language" not in cols:
            conn.execute(text(
                "ALTER TABLE users ADD COLUMN default_language VARCHAR(5) DEFAULT 'en'"
            ))
            added.append("default_language")
        conn.commit()
    return f"added columns: {added}" if added else "columns already present"
