"""
m126_run_manifests_and_replays.py
=================================
V75-1 steps 2 and 3 (SPEC-arrival-journal-and-replay §5, §6): `analysis_run_manifests` (what a run read, in its
order, with the LLM, prompt version and context hashes) and `analysis_run_context_snapshots` (the context the
signal prompt was built from, option B); `analysis_runs` gains `is_shadow` and `replay_of_id` (a replay is a shadow
run of another run); `signals` gains `promoted_from_id` (a signal promoted from a shadow signal). Idempotent.
"""
from migrations._dialect import add_column, is_sqlite, table_exists

MIGRATION_ID = "m126_run_manifests_and_replays"
DEPENDS_ON = ["m125_native_projections"]


def run(engine) -> dict:
    from core.models import AnalysisRunContextSnapshot, AnalysisRunManifest
    false = "0" if is_sqlite(engine) else "FALSE"
    done = []
    with engine.begin() as conn:
        if not table_exists(conn, "analysis_runs"):
            return {"migration": MIGRATION_ID, "done": []}
        for model in (AnalysisRunManifest, AnalysisRunContextSnapshot):
            if not table_exists(conn, model.__tablename__):
                model.__table__.create(conn, checkfirst=True)
                done.append(model.__tablename__)
        if add_column(conn, "analysis_runs", "is_shadow", f"BOOLEAN DEFAULT {false}"):
            done.append("analysis_runs.is_shadow")
        if add_column(conn, "analysis_runs", "replay_of_id",
                      "INTEGER REFERENCES analysis_runs(id) ON DELETE SET NULL"):
            done.append("analysis_runs.replay_of_id")
        if add_column(conn, "signals", "promoted_from_id", "INTEGER REFERENCES signals(id) ON DELETE SET NULL"):
            done.append("signals.promoted_from_id")
    return {"migration": MIGRATION_ID, "done": done}


upgrade = run
