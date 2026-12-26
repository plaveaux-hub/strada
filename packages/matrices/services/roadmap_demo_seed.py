"""
A realistic roadmap scenario for the critical path, at UAT volume (refinery, 2025-2027).

Creates a separate project — it never touches an existing one: 33 realizations (2 without dates),
43 Data Capabilities with today's PPSD levels, plans, effects, DC → RE links (reliance, needed level,
action) and IDF impacts. Capabilities are real DOM capabilities; everything else is illustrative.

    python scripts/seed_roadmap_demo.py [--name "Petronor — roadmap demo"] [--owner admin]
"""
from __future__ import annotations

from datetime import date

from sqlalchemy.orm import Session

from core.models import (
    DCRELink, DCStateIndicator, DOMActivation, DOMNode, Project, ProjectEdge, ProjectNode, REEffect, User,
)

DC = {
    "DS": "GOVERN.L2.1.L3.1", "GF": "GOVERN.L2.2.L3.1", "CMP": "GOVERN.L2.2.L3.2", "OS": "GOVERN.L2.2.L3.3",
    "ARC": "GOVERN.L2.3.L3.1", "SEC": "GOVERN.L2.3.L3.2", "LIT": "GOVERN.L2.1.L3.5", "AIP": "GOVERN.L2.1.L3.4",
    "AINV": "GOVERN.L2.2.L3.6", "MGOV": "GOVERN.L2.2.L3.5", "RBA": "MANAGE.L2.2.L3.1", "CLS": "MANAGE.L2.2.L3.2",
    "STD": "MANAGE.L2.3.L3.1", "MOD": "MANAGE.L2.3.L3.2", "MBG": "MANAGE.L2.3.L3.3", "LIN": "MANAGE.L2.3.L3.4",
    "MDM": "MANAGE.L2.4.L3.1", "DQ": "MANAGE.L2.4.L3.2", "RET": "MANAGE.L2.4.L3.4", "CORP": "MANAGE.L2.4.L3.7",
    "SLA": "MANAGE.L2.5.L3.1", "ORC": "BUILD.L2.1.L3.1", "RT": "BUILD.L2.1.L3.2", "BAT": "BUILD.L2.1.L3.3",
    "CDC": "BUILD.L2.1.L3.4", "TRX": "BUILD.L2.2.L3.1", "LAKE": "BUILD.L2.2.L3.2", "DWH": "BUILD.L2.2.L3.3",
    "FS": "BUILD.L2.3.L3.1", "MLP": "BUILD.L2.3.L3.2", "LLM": "BUILD.L2.3.L3.3", "REG": "BUILD.L2.3.L3.4",
    "BI": "RUN.L2.1.L3.1", "SSA": "RUN.L2.1.L3.2", "KPI": "RUN.L2.1.L3.6", "FCST": "RUN.L2.1.L3.4",
    "AA": "RUN.L2.2.L3.1", "GEN": "RUN.L2.2.L3.3", "DEC": "RUN.L2.2.L3.6", "OPS": "RUN.L2.3.L3.1",
    "OBS": "RUN.L2.3.L3.2", "FIN": "RUN.L2.3.L3.6", "AIM": "RUN.L2.3.L3.7",
}
# today, per PPSD dimension (people, process, system, data); missing = absent
TODAY = {
    "DS": "bbbb", "GF": "bbbb", "CMP": "oooo", "SEC": "bbbb", "ARC": "bbbb", "RBA": "bbbb", "CLS": "bbbb",
    "STD": "bbbb", "MOD": "bbbb", "MBG": "bbbb", "DQ": "bbbb", "TRX": "oooo", "BAT": "oooo", "RT": "bbbb",
    "DWH": "bbbb", "BI": "oooo", "KPI": "bbbb", "SSA": "bbbb", "OPS": "bbbb", "SLA": "bbab", "OS": "abaa",
}
CODE = {"a": "absent", "b": "basic", "o": "on_par", "l": "leading"}
DIMS = ("people", "process", "system", "data")

# name, subtype, start, end, effects "KEY>level@YYYY-MM[:dims]", needs "KEY:level" (+ "!" critical path, "~" helpful)
RES = [
    ("Data governance foundation", "programme", "2025-01", "2025-12", ["OS>b@2025-04", "OS>o@2025-11", "GF>o@2025-09"], ["CMP:b"]),
    ("Data Office operating model", "dc_initiative", "2025-02", "2025-08", ["DS>o@2025-08"], ["GF:b"]),
    ("Azure lakehouse", "programme", "2025-03", "2026-06", ["LAKE>b@2025-10", "ORC>b@2025-12", "LAKE>o@2026-06"], ["ARC:b!", "SEC:b"]),
    ("Identity and data access (Entra ID)", "change_request", "2025-04", "2025-10", ["RBA>o@2025-10"], ["CLS:b", "SEC:b"]),
    ("Data classification and protection", "dc_initiative", "2025-06", "2026-01", ["CLS>o@2026-01"], ["OS:b!", "CMP:b"]),
    ("Business glossary and catalogue", "dc_initiative", "2025-05", "2026-02", ["MBG>o@2025-12", "LIN>b@2026-02"], ["OS:b!", "LAKE:b~"]),
    ("SAP PM equipment master data clean-up", "dc_initiative", "2025-09", "2026-04", ["MDM>b@2026-01", "MDM>o@2026-04"], ["OS:b!", "DQ:o~"]),
    ("Quality rules for process and lab data", "dc_initiative", "2026-01", "2026-09", ["DQ>o@2026-09"], ["MBG:o!", "OS:o"]),
    ("Plant historian streaming to the lake", "programme", "2026-02", "2026-10", ["OBS>b@2026-08", "RT>o@2026-10"], ["LAKE:b!", "ORC:b"]),
    ("LIMS integration", "change_request", "2026-02", "2026-07", ["CDC>b@2026-05"], ["LAKE:b", "MDM:b"]),
    ("S/4HANA data migration", "programme", "2026-05", "2027-06", ["CDC>o@2026-12", "TRX>l@2027-06"], ["MDM:o!", "DQ:b", "MOD:b"]),
    ("Energy and emissions dashboard (CSRD)", "change_request", "2025-09", "2026-03", ["KPI>o@2026-03"], ["MBG:o", "LAKE:b~"]),
    ("Emissions data model and lineage", "dc_initiative", "2026-01", "2026-06", ["MOD>o@2026-05", "LIN>o@2026-06"], ["MBG:o", "STD:b"]),
    ("Predictive maintenance MVP — hydrocracker pumps", "mvp", "2026-07", "2027-02", ["FS>b@2026-12", "AA>b@2027-02"], ["RT:o!", "MDM:o", "DQ:o!", "MLP:b"]),
    ("ML platform (Azure ML)", "programme", "2026-07", "2027-03", ["MLP>b@2026-10", "MLP>o@2027-03", "REG>b@2027-03"], ["LAKE:o", "SEC:b"]),
    ("Predictive maintenance — compressors", "mvp", "2027-03", "2027-09", ["AA>o@2027-09"], ["AA:b!", "FS:b", "REG:b"]),
    ("Turnaround planning analytics", "mvp", "2027-03", "2027-09", ["DEC>b@2027-09"], ["AA:b!", "LAKE:o", "TRX:o"]),
    ("Furnace energy optimisation", "mvp", "2027-03", "2027-09", ["DEC>b@2027-08:ps"], ["RT:o", "AA:b", "MLP:o"]),
    ("Data quality monitoring and observability", "dc_initiative", "2026-07", "2027-02", ["OBS>o@2027-01", "OPS>o@2027-01"], ["LAKE:o", "DQ:b"]),
    ("Data platform FinOps", "change_request", "2026-07", "2026-12", ["FIN>b@2026-12"], ["LAKE:o"]),
    ("Self-service BI (Power BI governance)", "programme", "2026-01", "2026-12", ["SSA>o@2026-12"], ["DWH:b", "MBG:o", "RBA:o"]),
    ("Inventory and spare parts optimisation", "mvp", "2027-01", "2027-07", ["FCST>b@2027-07"], ["MDM:o", "TRX:o", "DQ:o"]),
    ("Crude blending optimiser", "mvp", "2027-10", "2028-03", ["DEC>o@2027-12"], ["DEC:b!", "RT:o", "AA:b"]),
    ("AI policy and governance", "dc_initiative", "2025-10", "2026-04", ["AIP>o@2026-03", "AINV>b@2026-04", "MGOV>b@2026-04"], ["GF:o"]),
    ("AI literacy programme", "programme", "2026-04", "2027-03", ["LIT>o@2026-12"], ["AIP:b"]),
    ("Maintenance knowledge base (RAG corpus)", "dc_initiative", "2026-09", "2027-03", ["CORP>b@2027-03"], ["MBG:o", "CLS:o", "AIP:o"]),
    ("GenAI maintenance assistant", "mvp", "2027-02", "2027-08", ["LLM>b@2027-05", "GEN>b@2027-08", "AIM>b@2027-08"], ["CORP:b!", "AINV:b", "MGOV:b", "RBA:o"]),
    ("Data retention and archiving (SAP ILM)", "change_request", "2026-10", "2027-04", ["RET>o@2027-04"], ["CMP:b", "TRX:o"]),
    ("Safety incident analytics", "mvp", "2027-05", "2027-10", ["KPI>l@2027-10:pd"], ["DQ:o", "CLS:o"]),
    ("SLA and data service catalogue", "dc_initiative", "2026-04", "2026-10", ["SLA>o@2026-10"], ["OPS:b"]),
    ("Lab data warehouse modernisation", "programme", "2026-07", "2027-04", ["DWH>o@2027-01"], ["LAKE:o", "MOD:o"]),
]
UNPLANNED = [("Customer master data (B2B fuels)", "programme"), ("Data marketplace with partners", "mvp")]
LV = {"b": "basic", "o": "on_par", "l": "leading", "a": "absent"}


def _month_end(label: str) -> date:
    import calendar
    y, m = int(label[:4]), int(label[5:7])
    return date(y, m, calendar.monthrange(y, m)[1])


def seed(db: Session, *, name: str = "Petronor — roadmap demo", owner: str = "admin") -> int:
    from packages.matrices.services import re_plan_service as rps

    user = db.query(User).filter(User.username == owner).first()
    if user is None:
        raise ValueError(f"No user '{owner}'.")
    missing = [v for v in DC.values() if db.get(DOMNode, v) is None]
    if missing:
        raise ValueError(f"DOM taxonomy not loaded ({len(missing)} capabilities missing): start STRADA once first.")
    p = Project(name=name, client="Petronor (illustrative)", description=(
        "Illustrative roadmap scenario for the critical path: realizations, plans, effects and DC needs. "
        "Capabilities are real DOM capabilities; realizations and dates are not."), owner_id=user.id)
    db.add(p)
    db.flush()
    for key, dc in DC.items():
        db.add(DOMActivation(project_id=p.id, dom_node_id=dc, active=True, driver="baseline"))
        lv = TODAY.get(key, "aaaa")
        for dim, c in zip(DIMS, lv):
            db.add(DCStateIndicator(project_id=p.id, dc_anchor_id=dc, dimension="ppsd", ppsd_sub=dim,
                                    current_value=CODE[c], current_level=CODE[c], updated_by=user.id))
    db.commit()
    for i, (re_name, sub, s, e, effects, needs) in enumerate(RES):
        node = ProjectNode(project_id=p.id, level="realization", name=re_name, node_subtype=sub, sort_order=i)
        db.add(node)
        db.commit()
        rps.upsert_plan(db, project_id=p.id, re_node_id=node.id, user_id=user.id, grain="month", start=s, end=e,
                        reason="Roadmap demo scenario")
        acting = {}
        for spec in effects:
            head, _, dims = spec.partition(":")
            key_lvl, _, when = head.partition("@")
            key, _, lvl = key_lvl.partition(">")
            for dim in (DIMS if not dims else [{"p": "people", "r": "process", "s": "system", "d": "data"}[c] for c in dims]):
                db.add(REEffect(project_id=p.id, re_node_id=node.id, dom_node_id=DC[key], dimension=dim,
                                to_level=LV[lvl], effect_label=when, effect_date=_month_end(when), source="analyst"))
            acting[key] = "creation" if TODAY.get(key, "aaaa") == "aaaa" else "evolution"
        relying = {}
        for spec in needs:
            key, _, rest = spec.partition(":")
            relying[key] = (LV[rest[0]], "helpful" if "~" in rest else "required", "critical_path" if "!" in rest else "standard")
        for key in set(acting) | set(relying):
            lvl, rel, crit = relying.get(key, (None, None, None))
            db.add(DCRELink(project_id=p.id, dc_node_id=DC[key], re_node_id=node.id, reliance=rel,
                            criticality=crit if rel == "required" else None, required_level=lvl if rel else None,
                            dc_action=acting.get(key), ownership="data_office" if key in acting else None,
                            created_by=user.id))
            impact = ("critical" if crit == "critical_path" else "highly_significant" if rel == "required"
                      else "some_value" if rel == "helpful" else "significant")
            db.add(ProjectEdge(project_id=p.id, source_type="dom_node", source_id=DC[key], target_type="project_node",
                               target_id=str(node.id), matrix_type="IDF", impact=impact, created_by=user.id))
        db.commit()
    for i, (re_name, sub) in enumerate(UNPLANNED):
        db.add(ProjectNode(project_id=p.id, level="realization", name=re_name, node_subtype=sub, sort_order=100 + i))
    db.commit()
    return p.id
