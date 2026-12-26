"""
m122_signal_dc_targets.py
=========================
`signal_dc_targets` (V75-2, SPEC-native-dc-review §4): the DCs a signal is attached to — one or more anchors, or
one or more native DCs, never both (R1). No back-fill: a signal without row keeps its `signals.dc_anchor_id` as its
single anchor, so every existing signal and every signal the pipeline writes stays valid. Idempotent.
"""
from migrations._dialect import table_exists

MIGRATION_ID = "m122_signal_dc_targets"
DEPENDS_ON = ["m121_native_targets"]


def run(engine) -> dict:
    from core.models import SignalDCTarget
    with engine.begin() as conn:
        if not table_exists(conn, "signals") or table_exists(conn, SignalDCTarget.__tablename__):
            return {"migration": MIGRATION_ID, "done": []}
        SignalDCTarget.__table__.create(conn, checkfirst=True)
    return {"migration": MIGRATION_ID, "done": [SignalDCTarget.__tablename__]}


upgrade = run
