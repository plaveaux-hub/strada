"""
m083 — DOM-DL adherence: EUF precondition provenance + Pareto distance.

Adds to feasibility_scores:
  precondition_provenance  TEXT (JSON) — per-sub-criterion provenance for the
        three EUF preconditions: {"dependencies_bound": "derived",
        "data_prerequisites_met": "defaulted", "skill_prerequisites_met":
        "assessed"}. Values: 'assessed' (analyst input), 'derived' (computed
        from the DC graph / linked RE), 'defaulted' (variant heuristic).

Adds to decision_options:
  pareto_distance  FLOAT — the geometric Pareto distance to the ideal point
        (the value previously stored in delta_of_perfection). delta_of_perfection
        is reimplemented per DF §5.5 (cost-ratio vs perfection tolerance); the
        legacy geometric value migrates here so both measures coexist.

Rationale (DOM-DL adherence audit, June 2026)
---------------------------------------------
ADH-01: the DF (§5.3 "Bound to Feature") requires all three feasibility
preconditions to be *assessed*, not defaulted. Phase 1 derives them from
the DC dependency graph and linked Realizations and records the provenance
so the analyst can see what was assessed vs derived vs defaulted.

ADH-02: the DF (§5.5) defines Delta of Perfection as a cost-ratio compared
to a configured perfection tolerance, not a geometric distance. Separating
pareto_distance from delta_of_perfection lets both coexist without one
overwriting the other's semantics.

Idempotent: checks column existence before ALTER (F10 policy, m065+).
"""
from sqlalchemy import text

MIGRATION_ID = "m083_domdl_adh_calculations"
DEPENDS_ON   = ["m082_validation_external_evidence"]


def _column_exists(conn, table: str, column: str, sqlite: bool) -> bool:
    if sqlite:
        rows = conn.execute(text(f"PRAGMA table_info({table})")).fetchall()
        return any(r[1] == column for r in rows)
    rows = conn.execute(text(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_name = :t AND column_name = :c"
    ), {"t": table, "c": column}).fetchall()
    return len(rows) > 0


def upgrade(engine) -> str:
    from migrations._dialect import is_sqlite
    sqlite = is_sqlite(engine)
    added = []

    with engine.begin() as conn:
        if not _column_exists(conn, "feasibility_scores",
                              "precondition_provenance", sqlite):
            conn.execute(text(
                "ALTER TABLE feasibility_scores "
                "ADD COLUMN precondition_provenance TEXT"
            ))
            added.append("feasibility_scores.precondition_provenance")

        if not _column_exists(conn, "decision_options", "pareto_distance", sqlite):
            conn.execute(text(
                "ALTER TABLE decision_options "
                "ADD COLUMN pareto_distance FLOAT"
            ))
            added.append("decision_options.pareto_distance")

    if added:
        return "m083 upgrade: added " + ", ".join(added)
    return "m083 upgrade: columns already present — no-op"


def downgrade(engine) -> str:
    from migrations._dialect import is_sqlite
    if is_sqlite(engine):
        return "m083 downgrade: SQLite — drop columns manually if needed"
    with engine.begin() as conn:
        conn.execute(text(
            "ALTER TABLE feasibility_scores "
            "DROP COLUMN IF EXISTS precondition_provenance"
        ))
        conn.execute(text(
            "ALTER TABLE decision_options DROP COLUMN IF EXISTS pareto_distance"
        ))
    return "m083 downgrade: OK"


run = upgrade
