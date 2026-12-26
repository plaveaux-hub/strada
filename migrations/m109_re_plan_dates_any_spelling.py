"""
m109_re_plan_dates_any_spelling.py
==================================
m108 copied the dates typed in the Planning Gantt into the realization plans, but only when they were
spelled "2026", "2026-Q2" or "2026-03". Dates spelled otherwise ("Q2 2026", "03/2026", "2026-03-15",
"FY2026"...) were left out, so those realizations had no dates for the critical path. This re-runs the
copy with the tolerant reading (now in m108 too). Plans that already have dates are never touched.

Idempotent.
"""
import importlib

MIGRATION_ID = "m109_re_plan_dates_any_spelling"
DEPENDS_ON = ["m108_re_required_level_and_plan_dates"]


def run(engine) -> dict:
    m108 = importlib.import_module("migrations.m108_re_required_level_and_plan_dates")
    out = m108.run(engine)
    return {"migration": MIGRATION_ID, "done": out.get("done", [])}


upgrade = run
