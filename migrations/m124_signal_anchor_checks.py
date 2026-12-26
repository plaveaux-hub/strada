"""
m124_signal_anchor_checks.py
============================
`signal_anchor_checks` (V75-4, SPEC-native-dc-review §7): the anchor check of each signal — confirmed, anchor to
check (with better-fitting candidates and the section that supports them), DC to identify (People), or undecided —
and the analyst's resolution. Idempotent.
"""
from migrations._dialect import table_exists

MIGRATION_ID = "m124_signal_anchor_checks"
DEPENDS_ON = ["m123_ruptures_and_levers"]


def run(engine) -> dict:
    from core.models import SignalAnchorCheck
    with engine.begin() as conn:
        if not table_exists(conn, "signals") or table_exists(conn, SignalAnchorCheck.__tablename__):
            return {"migration": MIGRATION_ID, "done": []}
        SignalAnchorCheck.__table__.create(conn, checkfirst=True)
    return {"migration": MIGRATION_ID, "done": [SignalAnchorCheck.__tablename__]}


upgrade = run
