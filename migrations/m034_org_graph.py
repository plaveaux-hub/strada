"""
m034 — OrgUnit Graph Model (v0.23)

Transforms OrgUnitRelation from a strict parent/child tree into a
flexible named directed graph.

Changes:
  org_unit_relations:
    + source_ou_id   INTEGER  (canonical FROM node — mirrors child_ou_id)
    + target_ou_id   INTEGER  (canonical TO node   — mirrors parent_ou_id)
    + relation_type  TEXT     DEFAULT 'part_of'
    + is_primary     INTEGER  DEFAULT 1
    + source         TEXT     DEFAULT 'manual'

  Backfill: existing rows get source_ou_id=child_ou_id,
            target_ou_id=parent_ou_id, relation_type='part_of'

No destructive changes — child_ou_id / parent_ou_id kept for compat.
"""

from sqlalchemy import text
from sqlalchemy.engine import Engine


def run(engine: Engine) -> None:
    with engine.connect() as conn:

        # ── source_ou_id ──────────────────────────────────────────────────────
        try:
            conn.execute(text(
                "ALTER TABLE org_unit_relations ADD COLUMN source_ou_id INTEGER"
            ))
            conn.commit()
        except Exception:
            conn.rollback()

        # ── target_ou_id ──────────────────────────────────────────────────────
        try:
            conn.execute(text(
                "ALTER TABLE org_unit_relations ADD COLUMN target_ou_id INTEGER"
            ))
            conn.commit()
        except Exception:
            conn.rollback()

        # ── relation_type ─────────────────────────────────────────────────────
        try:
            conn.execute(text(
                "ALTER TABLE org_unit_relations ADD COLUMN "
                "relation_type TEXT NOT NULL DEFAULT 'part_of'"
            ))
            conn.commit()
        except Exception:
            conn.rollback()

        # ── is_primary ────────────────────────────────────────────────────────
        try:
            conn.execute(text(
                "ALTER TABLE org_unit_relations ADD COLUMN "
                "is_primary INTEGER NOT NULL DEFAULT 1"
            ))
            conn.commit()
        except Exception:
            conn.rollback()

        # ── source (provenance) ───────────────────────────────────────────────
        try:
            conn.execute(text(
                "ALTER TABLE org_unit_relations ADD COLUMN "
                "source TEXT DEFAULT 'manual'"
            ))
            conn.commit()
        except Exception:
            conn.rollback()

        # ── Backfill source_ou_id / target_ou_id from legacy columns ─────────
        conn.execute(text("""
            UPDATE org_unit_relations
               SET source_ou_id = child_ou_id,
                   target_ou_id = parent_ou_id
             WHERE source_ou_id IS NULL
               AND child_ou_id  IS NOT NULL
               AND parent_ou_id IS NOT NULL
        """))
        conn.commit()

        # ── Indexes ───────────────────────────────────────────────────────────
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_org_rel_source "
            "ON org_unit_relations(project_id, source_ou_id)"
        ))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_org_rel_target "
            "ON org_unit_relations(project_id, target_ou_id)"
        ))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_org_rel_type "
            "ON org_unit_relations(project_id, relation_type)"
        ))
        conn.commit()
