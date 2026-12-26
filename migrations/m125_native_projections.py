"""
m125_native_projections.py
==========================
V75-7b (SPEC-native-dc-review §6, per native, no aggregate): a TIF projection can be made for a native DC.
`future_projections` gains `native_id` (FK `dc_natives`, ON DELETE SET NULL); `dc_anchor_id` keeps the native's
first anchor, so a projection stays readable under its anchor. Idempotent.
"""
from migrations._dialect import add_column

MIGRATION_ID = "m125_native_projections"
DEPENDS_ON = ["m124_signal_anchor_checks"]


def run(engine) -> dict:
    with engine.begin() as conn:
        added = add_column(conn, "future_projections", "native_id",
                           "INTEGER REFERENCES dc_natives(id) ON DELETE SET NULL")
    return {"migration": MIGRATION_ID, "done": ["future_projections.native_id"] if added else []}


upgrade = run
