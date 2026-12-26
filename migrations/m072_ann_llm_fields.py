"""
m072_ann_llm_fields.py

LLM Enrichment Layer — WP-A (Data Foundation).

Adds LLM injection fields to work_annotations and annotation marker
colour settings to projects.

work_annotations:
    llm_eligible  BOOLEAN    NOT NULL DEFAULT 0
    llm_role      VARCHAR(20)
    llm_weight    FLOAT

projects:
    ann_marker_critical_bg  VARCHAR(7)  DEFAULT '#FEF9C3'
    ann_marker_critical_fg  VARCHAR(7)  DEFAULT '#92400E'
    ann_marker_exclude_bg   VARCHAR(7)  DEFAULT '#F3F4F6'
    ann_marker_exclude_fg   VARCHAR(7)  DEFAULT '#6B7280'

Idempotent: uses column_exists() — compatible with all SQLite versions.
(IF NOT EXISTS on ALTER TABLE requires SQLite >= 3.37 — not universally available.)
"""
from sqlalchemy import text
from migrations._dialect import column_exists


def run(engine):
    with engine.begin() as conn:

        # ── work_annotations ─────────────────────────────────────────────────
        if not column_exists(conn, "work_annotations", "llm_eligible"):
            conn.execute(text(
                "ALTER TABLE work_annotations ADD COLUMN llm_eligible BOOLEAN NOT NULL DEFAULT 0"
            ))

        if not column_exists(conn, "work_annotations", "llm_role"):
            conn.execute(text(
                "ALTER TABLE work_annotations ADD COLUMN llm_role VARCHAR(20)"
            ))

        if not column_exists(conn, "work_annotations", "llm_weight"):
            conn.execute(text(
                "ALTER TABLE work_annotations ADD COLUMN llm_weight FLOAT"
            ))

        # CREATE INDEX IF NOT EXISTS is supported on all SQLite versions
        conn.execute(text("""
            CREATE INDEX IF NOT EXISTS ix_work_annotations_llm_eligible
            ON work_annotations (project_id, llm_eligible)
        """))

        # ── projects — marker colour settings ────────────────────────────────
        colour_cols = [
            ("ann_marker_critical_bg", "'#FEF9C3'"),
            ("ann_marker_critical_fg", "'#92400E'"),
            ("ann_marker_exclude_bg",  "'#F3F4F6'"),
            ("ann_marker_exclude_fg",  "'#6B7280'"),
        ]
        for col, default in colour_cols:
            if not column_exists(conn, "projects", col):
                conn.execute(text(
                    f"ALTER TABLE projects ADD COLUMN {col} VARCHAR(7) DEFAULT {default}"
                ))


def downgrade(engine) -> str:
    """
    Rollback m072 — removes LLM injection columns from work_annotations
    and marker colour columns from projects.

    Note: DROP COLUMN requires SQLite >= 3.35 (2021-03-12).
    On older SQLite, this is documented-only.
    """
    from migrations._dialect import is_sqlite as _is_sqlite
    with engine.begin() as conn:
        if _is_sqlite(engine):
            # SQLite < 3.35 doesn't support DROP COLUMN reliably
            return (
                "m072 downgrade (SQLite): "
                "DROP COLUMN not supported on this SQLite version. "
                "Remove llm_eligible, llm_role, llm_weight from work_annotations "
                "and ann_marker_* from projects manually if needed."
            )
        # PostgreSQL — full rollback
        for col in ("llm_eligible", "llm_role", "llm_weight"):
            conn.execute(__import__("sqlalchemy").text(
                f"ALTER TABLE work_annotations DROP COLUMN IF EXISTS {col}"
            ))
        for col in ("ann_marker_critical_bg", "ann_marker_critical_fg",
                    "ann_marker_exclude_bg", "ann_marker_exclude_fg"):
            conn.execute(__import__("sqlalchemy").text(
                f"ALTER TABLE projects DROP COLUMN IF EXISTS {col}"
            ))
    return "m072 downgrade: OK"
