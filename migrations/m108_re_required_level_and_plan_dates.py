"""
m108_re_required_level_and_plan_dates.py
========================================
1. dc_re_links.required_level: the commitment level a realization needs from a DC it relies on
   (absent | basic | on_par | leading). NULL = Basic, the default of the critical path.
2. One source of truth for the dates of a realization: its plan (re_plans). Dates typed in the
   Planning Gantt before this version were stored on the node (project_nodes.roadmap_start/end) and
   ignored by the realization detail. For every realization whose plan has no dates yet, those
   labels are copied into its plan (grain inferred from the labels: "2026" year, "2026-Q2" quarter,
   "2026-03" month; the finer of the two, the other expanded exactly), with a revision recording the copy. Labels that cannot be read are left alone.

Idempotent.
"""
import calendar
import json
import logging
import re
from datetime import date, datetime

from sqlalchemy import inspect, text

from migrations._dialect import table_exists

MIGRATION_ID = "m108_re_required_level_and_plan_dates"
DEPENDS_ON = ["m107_dc_relations_owl"]
log = logging.getLogger("strada.migrations")


def label_grain(label: str):
    """(grain, normalised label) of a period label, None if unreadable. Accepted spellings:
    year "2026", "FY2026"; quarter "2026-Q2", "2026 Q2", "2026Q2", "Q2 2026", "Q2-2026", "Q2/2026",
    "T2 2026" (French trimestre); month "2026-03", "2026/3", "03/2026", "03-2026"; a day
    ("2026-03-15", "15/03/2026") is read as its month."""
    s = re.sub(r"\s+", " ", (label or "").strip().upper())
    if not s:
        return None
    m = re.fullmatch(r"(?:FY ?)?(\d{4})", s)
    if m:
        return "year", m.group(1)
    m = re.fullmatch(r"(\d{4}) ?[-/ ]? ?[QT]([1-4])", s) or None
    if m:
        return "quarter", f"{m.group(1)}-Q{m.group(2)}"
    m = re.fullmatch(r"[QT]([1-4]) ?[-/ ]? ?(\d{4})", s)
    if m:
        return "quarter", f"{m.group(2)}-Q{m.group(1)}"
    for pat, yi, mi in ((r"(\d{4})[-/.](\d{1,2})", 1, 2), (r"(\d{1,2})[-/.](\d{4})", 2, 1),
                        (r"(\d{4})[-/.](\d{1,2})[-/.]\d{1,2}(?:[T ].*)?", 1, 2),
                        (r"\d{1,2}[-/.](\d{1,2})[-/.](\d{4})", 2, 1)):
        m = re.fullmatch(pat, s)
        if m and 1 <= int(m.group(mi)) <= 12:
            return "month", f"{m.group(yi)}-{int(m.group(mi)):02d}"
    return None


GRAIN_RANK = {"month": 0, "quarter": 1, "year": 2}


def to_grain(label: str, grain: str, *, end: bool) -> str:
    """Express a normalised label at a finer or equal grain (year → quarter → month), exactly."""
    g, s = label_grain(label)
    y = int(s[:4])
    if grain == g:
        return s
    if g == "year":
        return f"{y}-Q{4 if end else 1}" if grain == "quarter" else f"{y}-{12 if end else 1:02d}"
    if g == "quarter" and grain == "month":
        q = int(s[-1])
        return f"{y}-{(q * 3 if end else q * 3 - 2):02d}"
    raise ValueError(f"cannot express {s} as a {grain}")


def bounds(label: str, grain: str, *, end: bool) -> date:
    y = int(label[:4])
    if grain == "year":
        return date(y, 12, 31) if end else date(y, 1, 1)
    if grain == "quarter":
        q = int(label[-1])
        m = q * 3 if end else q * 3 - 2
    else:
        m = int(label[5:7])
    return date(y, m, calendar.monthrange(y, m)[1] if end else 1)


def run(engine) -> dict:
    done = []
    with engine.begin() as conn:
        if table_exists(conn, "dc_re_links"):
            cols = {c["name"] for c in inspect(conn).get_columns("dc_re_links")}
            if "required_level" not in cols:
                conn.execute(text("ALTER TABLE dc_re_links ADD COLUMN required_level VARCHAR(10)"))
                done.append("dc_re_links.required_level")
        if not (table_exists(conn, "re_plans") and table_exists(conn, "project_nodes")):
            return {"migration": MIGRATION_ID, "done": done}
        rows = conn.execute(text(
            "SELECT id, project_id, roadmap_start, roadmap_end FROM project_nodes "
            "WHERE level = 'realization' AND (roadmap_start IS NOT NULL OR roadmap_end IS NOT NULL)")).fetchall()
        copied = 0
        for node_id, project_id, rs, rend in rows:
            plan = conn.execute(text(
                "SELECT id, grain, baseline_start_label, baseline_end_label, forecast_start_label, forecast_end_label "
                "FROM re_plans WHERE re_node_id = :n"), {"n": node_id}).fetchone()
            if plan is not None and any(plan[2:6]):
                continue                                   # the plan already has dates: it wins
            parsed = [label_grain(x) if x and x.strip() else None for x in (rs, rend)]
            if not any(parsed):
                continue
            if any(x is None and raw and raw.strip() for x, raw in zip(parsed, (rs, rend))):
                log.warning("m108: realization %s keeps unreadable roadmap dates %r → %r", node_id, rs, rend)
                continue
            grains = [p[0] for p in parsed if p]
            grain = min(grains, key=lambda g: GRAIN_RANK[g])          # the finest one: the other is expanded exactly
            s = to_grain(parsed[0][1], grain, end=False) if parsed[0] else None
            e = to_grain(parsed[1][1], grain, end=True) if parsed[1] else None
            sd = bounds(s, grain, end=False) if s else None
            ed = bounds(e, grain, end=True) if e else None
            if sd and ed and ed < sd:
                log.warning("m108: realization %s keeps roadmap dates ending before they start", node_id)
                continue
            now = datetime.utcnow()
            values = {"g": grain, "s": s, "e": e, "sd": sd, "ed": ed, "now": now}
            if plan is None:
                conn.execute(text(
                    "INSERT INTO re_plans (project_id, re_node_id, lifecycle, grain, baseline_start_label, "
                    "baseline_end_label, baseline_start, baseline_end, forecast_start_label, forecast_end_label, "
                    "forecast_start, forecast_end, created_at, updated_at) VALUES (:p, :n, 'proposed', :g, :s, :e, "
                    ":sd, :ed, :s, :e, :sd, :ed, :now, :now)"), {**values, "p": project_id, "n": node_id})
                plan_id = conn.execute(text("SELECT id FROM re_plans WHERE re_node_id = :n"), {"n": node_id}).scalar()
            else:
                plan_id = plan[0]
                conn.execute(text(
                    "UPDATE re_plans SET grain = :g, baseline_start_label = :s, baseline_end_label = :e, "
                    "baseline_start = :sd, baseline_end = :ed, forecast_start_label = :s, forecast_end_label = :e, "
                    "forecast_start = :sd, forecast_end = :ed, updated_at = :now WHERE id = :id"), {**values, "id": plan_id})
            if table_exists(conn, "re_plan_revisions"):
                snap = json.dumps({"grain": grain, "baseline_start_label": s, "baseline_end_label": e,
                                   "forecast_start_label": s, "forecast_end_label": e,
                                   "copied_from": "Planning Gantt (project_nodes.roadmap_start/end)"})
                conn.execute(text(
                    "INSERT INTO re_plan_revisions (plan_id, revised_at, source, reason, snapshot) "
                    "VALUES (:pl, :now, 'analyst', :r, :snap)"),
                    {"pl": plan_id, "now": now, "r": "Dates copied from the Planning Gantt (m108)", "snap": snap})
            copied += 1
        if copied:
            done.append(f"{copied} realization(s): Gantt dates copied into the plan")
    return {"migration": MIGRATION_ID, "done": done}


upgrade = run
