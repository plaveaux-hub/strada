from sqlalchemy import inspect as sa_inspect
"""
m062_analysis_mode — UX-CORPUS-01

Adds analysis_mode column to analysis_runs.
Values: 'baselining' | 'signal_detection' | NULL (legacy)
"""
from sqlalchemy import text

def run(engine):
    with engine.connect() as conn:
        try:
            conn.execute(text(
                "ALTER TABLE analysis_runs ADD COLUMN analysis_mode TEXT DEFAULT NULL"
            ))
            conn.commit()
        except Exception as e:
            if "duplicate column" in str(e).lower() or "already exists" in str(e).lower():
                pass  # Already applied — idempotent
            else:
                raise
    return "analysis_mode column added to analysis_runs"


def downgrade(engine) -> str:
    """
    Rollback: remove analysis_mode column from analysis_runs.

    SQLite does not support DROP COLUMN before version 3.35.0.
    We use a safe CREATE+INSERT+DROP+RENAME pattern for broad compatibility.
    On SQLite >= 3.35.0 (Python 3.10+ ships 3.39+), ALTER TABLE DROP COLUMN
    works directly — we try that first and fall back to the reconstruct pattern.
    """
    with engine.connect() as conn:
        try:
            # Fast path: SQLite 3.35+
            conn.execute(text("ALTER TABLE analysis_runs DROP COLUMN analysis_mode"))
            conn.commit()
        except Exception:
            # Fallback: reconstruct without the column
            # 1. Get current column list minus analysis_mode
            result = sa_inspect(conn).get_columns("analysis_runs")
            cols = [row[1] for row in result if row[1] != "analysis_mode"]
            cols_sql = ", ".join(cols)

            conn.execute(text(f"""
                CREATE TABLE IF NOT EXISTS _analysis_runs_backup AS
                SELECT {cols_sql} FROM analysis_runs
            """))
            conn.execute(text("DROP TABLE analysis_runs"))
            conn.execute(text(f"""
                CREATE TABLE analysis_runs AS
                SELECT {cols_sql} FROM _analysis_runs_backup
            """))
            conn.execute(text("DROP TABLE _analysis_runs_backup"))
            conn.commit()
    return "m062_analysis_mode: rolled back — analysis_mode column removed"
