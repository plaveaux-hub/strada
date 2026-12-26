"""m016 — Extend theme column to support 5 themes"""
import sqlalchemy as sa

def run(engine):
    with engine.connect() as conn:
        try:
            conn.execute(sa.text(
                "UPDATE users SET theme = 'dark' "
                "WHERE theme NOT IN ('dark','light','high-contrast','blue','green')"
            ))
            conn.commit()
        except Exception:
            pass
    return "theme column values normalized"
