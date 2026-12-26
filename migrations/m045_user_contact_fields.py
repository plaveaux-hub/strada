from sqlalchemy import inspect as sa_inspect
"""
m045 — User contact fields: email, phone_office, phone_mobile

Adds three optional contact fields to the users table.
Non-destructive: all columns nullable with no default (existing rows → NULL).
"""

from sqlalchemy import text


def run(engine) -> str:
    with engine.connect() as conn:
        cols = [c["name"] for c in sa_inspect(conn).get_columns("users")]

        added = []
        for col, ddl in [
            ("email",        "TEXT"),
            ("phone_office", "TEXT"),
            ("phone_mobile", "TEXT"),
        ]:
            if col not in cols:
                conn.execute(text(f"ALTER TABLE users ADD COLUMN {col} {ddl}"))
                added.append(col)

        conn.commit()

    if added:
        return f"m045: added columns to users: {', '.join(added)}"
    return "m045: user contact fields already present — skipped"
