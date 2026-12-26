"""
m128_native_holders.py
======================
`dc_natives.assigned_to` (PA-R7 of the project-admin journey review): a native capability may have a holder of its
own; without one it follows the holder of its anchors. Idempotent.
"""
from migrations._dialect import add_column

MIGRATION_ID = "m128_native_holders"
DEPENDS_ON = ["m127_reference_proposals"]


def run(engine) -> dict:
    with engine.begin() as conn:
        added = add_column(conn, "dc_natives", "assigned_to", "INTEGER REFERENCES users(id) ON DELETE SET NULL")
    return {"migration": MIGRATION_ID, "done": ["dc_natives.assigned_to"] if added else []}


upgrade = run
