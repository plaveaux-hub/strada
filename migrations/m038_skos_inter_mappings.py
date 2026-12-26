"""
m038_skos_inter_mappings — SKOS Inter-Schema Mapping & DOM Metadata Pipeline (v0.32)

Creates:
  skos_inter_mappings     — cross-schema SKOS alignment: DOM taxonomy ↔ enterprise model

Adds columns to existing tables:
  project_documents       — metadata_ready (Boolean, default False)
  document_passages       — chunk_metadata (Text), metadata_skipped (Boolean), metadata_confidence (Float)
  signals                 — metadata_confidence (Float), discount_factor (Float, default 0.5)
  sdri_snapshots          — mapping_consistency_rate (Float)

Non-destructive: all new columns are nullable or have safe defaults.
No backfill required — NULL / False / 0.5 are correct initial states.
"""

from sqlalchemy import text
from sqlalchemy.engine import Engine
from migrations._dialect import pk_col


def run(engine: Engine) -> str:
    with engine.connect() as conn:

        # ── 1. skos_inter_mappings ────────────────────────────────────────────
        conn.execute(text(f"""
            CREATE TABLE IF NOT EXISTS skos_inter_mappings (
                id              {pk_col(engine)},
                tenant_id       TEXT    NOT NULL DEFAULT 'default',
                project_id      INTEGER NOT NULL REFERENCES projects(id),
                source_type     TEXT    NOT NULL,
                source_id       TEXT    NOT NULL,
                source_label    TEXT    NOT NULL,
                target_type     TEXT    NOT NULL,
                target_id       TEXT    NOT NULL,
                target_label    TEXT    NOT NULL,
                relation_type   TEXT    NOT NULL,
                confidence      REAL    NOT NULL,
                ai_rationale    TEXT,
                validated       INTEGER NOT NULL DEFAULT 0,
                validated_by    INTEGER REFERENCES users(id),
                validated_at    TIMESTAMP,
                status          TEXT    NOT NULL DEFAULT 'active',
                phase           INTEGER NOT NULL DEFAULT 1,
                discount_factor REAL    NOT NULL DEFAULT 0.5,
                notes           TEXT,
                created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE (project_id, source_id, target_label, relation_type)
            )
        """))

        conn.execute(text("""
            CREATE INDEX IF NOT EXISTS ix_skos_inter_mappings_project
            ON skos_inter_mappings (project_id)
        """))
        conn.execute(text("""
            CREATE INDEX IF NOT EXISTS ix_skos_inter_mappings_source
            ON skos_inter_mappings (source_id)
        """))
        conn.execute(text("""
            CREATE INDEX IF NOT EXISTS ix_skos_inter_mappings_validated
            ON skos_inter_mappings (validated)
        """))
        conn.execute(text("""
            CREATE INDEX IF NOT EXISTS ix_skos_inter_mappings_phase
            ON skos_inter_mappings (phase)
        """))

        # ── 2. project_documents — metadata_ready ────────────────────────────
        try:
            conn.execute(text(
                "ALTER TABLE project_documents ADD COLUMN metadata_ready INTEGER NOT NULL DEFAULT 0"
            ))
        except Exception:
            pass  # column already exists (re-run safety)

        # ── 3. document_passages — chunk_metadata, metadata_skipped, metadata_confidence ──
        for col_sql in [
            "ALTER TABLE document_passages ADD COLUMN chunk_metadata TEXT",
            "ALTER TABLE document_passages ADD COLUMN metadata_skipped INTEGER DEFAULT 0",
            "ALTER TABLE document_passages ADD COLUMN metadata_confidence REAL",
        ]:
            try:
                conn.execute(text(col_sql))
            except Exception:
                pass

        # ── 4. signals — metadata_confidence, discount_factor ────────────────
        for col_sql in [
            "ALTER TABLE signals ADD COLUMN metadata_confidence REAL",
            "ALTER TABLE signals ADD COLUMN discount_factor REAL NOT NULL DEFAULT 0.5",
        ]:
            try:
                conn.execute(text(col_sql))
            except Exception:
                pass

        # ── 5. sdri_snapshots — mapping_consistency_rate ─────────────────────
        try:
            conn.execute(text(
                "ALTER TABLE sdri_snapshots ADD COLUMN mapping_consistency_rate REAL"
            ))
        except Exception:
            pass

        conn.commit()

    return (
        "m038: created skos_inter_mappings (4 indexes) + "
        "6 columns across project_documents / document_passages / signals / sdri_snapshots"
    )
