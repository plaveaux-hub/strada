"""
m101_dc_budget_share.py
=======================
F-01 (decided 17 November 2026, options 1 and 3): the share of a Realization's budget that goes
to a DC it changes, adjustable on the DC↔RE link.

dc_re_links.budget_share   percent (0–100) of the RE's build budget and running cost counted for
                           this DC. NULL = the RE's remaining share is split equally between the
                           DCs it changes without an explicit share.

Idempotent.
"""
from migrations._dialect import add_column, table_exists

MIGRATION_ID = "m101_dc_budget_share"
DEPENDS_ON = ["m100_document_versions"]


def run(engine) -> dict:
    done = []
    with engine.begin() as conn:
        if table_exists(conn, "dc_re_links") and add_column(conn, "dc_re_links", "budget_share", "NUMERIC(5,2)"):
            done.append("dc_re_links.budget_share")
    return {"migration": MIGRATION_ID, "done": done}


upgrade = run
