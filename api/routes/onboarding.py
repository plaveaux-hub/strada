"""
api/routes/onboarding.py — R-UX-5 (FR-01-01 / FR-01-04)

POST /api/v1/onboarding/seed-demo
    Create a pre-populated demo project for the current user.

    Idempotent: if the user already has a demo project (identified by the
    DEMO_PROJECT_MARKER in the description), return its ID without creating
    a new one.

    The demo project contains:
      - 9 activated DOM Data Capabilities, across the four macro-processes (GOVERN, MANAGE, BUILD, RUN)
      - 3 BT, 3 CC, 3 BP, 3 RE nodes with matrix edges
      - 1 closed CollectionRun + 1 completed AnalysisRun
      - 6 pre-validated signals (strong + moderate + weak mix)
      - 5 glossary terms (validated)

    This gives a new analyst a fully navigable project on their first login
    without requiring a real corpus analysis run.
"""
from core.timeutil import utcnow

import logging
from datetime import timedelta

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response as FastAPIResponse
from sqlalchemy.orm import Session

from core.auth import get_current_user
from core.database import get_db

logger = logging.getLogger("strada.onboarding")

router = APIRouter(prefix="/api/v1/onboarding", tags=["onboarding"])

# ── Demo project marker ───────────────────────────────────────────────────────
# Stored in description so we can find the demo project on re-entry.
DEMO_PROJECT_MARKER = "__strada_demo_v1__"

# ── Content constants (same as training_seed.py, adapted for personal demo) ───

_DEMO_DCS = [
    ("GOVERN.L2.1",           "Data Strategy & Direction"),
    ("GOVERN.L2.2",         "Data Governance & Oversight"),
    ("GOVERN.L2.2.L3.1", "Governance Framework & Decision Rights"),
    ("GOVERN.L2.2.L3.3",      "Ownership & Stewardship"),
    ("MANAGE.L2.1",        "Data Economics & Performance"),
    ("MANAGE.L2.4.L3.2",           "Data Quality Management"),
    ("BUILD.L2.1",                    "Data Integration & Ingestion"),
    ("BUILD.L2.2",                 "Data Platform & Storage"),
    ("RUN.L2.1.L3.1",              "Business Intelligence & Reporting Delivery"),
]

_BUSINESS_TARGETS = [
    "Accelerate time-to-insight for commercial decisions",
    "Achieve regulatory data compliance by Q4",
    "Reduce data duplication costs by 30%",
]
_CRITICAL_CAPABILITIES = [
    "Trusted and governed data assets",
    "Real-time data availability for operations",
    "Data-driven decision culture",
]
_BUSINESS_PROCESSES = [
    "Customer data onboarding",
    "Financial reporting consolidation",
    "Operational analytics delivery",
]
_REALIZATIONS = [
    "Data Governance Programme",
    "Unified Data Platform initiative",
    "Data Literacy training campaign",
]

_SIGNALS = [
    {
        "description": "The data governance charter was signed by the ExCom but ownership accountabilities remain unclear at operational level — stewards have not been formally designated across business units.",
        "ppsd_dimension": "people",   "motivation": "risk",
        "direction": "degradation",   "intensity": "strong",
        "temporality": "present",     "ai_confidence": "high",
        "dc_anchor_id": "GOVERN.L2.2.L3.3",
        "status": "validated",
        "analyst_note": "Confirmed by interviews with 3 BU heads — stewardship roles exist on paper only.",
    },
    {
        "description": "The data quality monitoring process was recently automated using a commercial DQ tool, reducing manual checking effort by 60% on critical financial datasets.",
        "ppsd_dimension": "process",  "motivation": "value_capture",
        "direction": "reinforcement", "intensity": "moderate",
        "temporality": "past",        "ai_confidence": "high",
        "dc_anchor_id": "MANAGE.L2.4.L3.2",
        "status": "validated",
        "analyst_note": "Source: CIO presentation Q3 2025.",
    },
    {
        "description": "Legacy ETL pipelines are running on end-of-life infrastructure — vendor support ends in 6 months, creating a critical risk for data transport continuity.",
        "ppsd_dimension": "system",   "motivation": "risk",
        "direction": "degradation",   "intensity": "strong",
        "temporality": "present",     "ai_confidence": "high",
        "dc_anchor_id": "BUILD.L2.1",
        "status": "validated",
        "analyst_note": "Vendor EOL confirmed. Migration budget not yet approved.",
    },
    {
        "description": "No formal data valuation framework exists — investment decisions for data initiatives are made without quantitative ROI assessment.",
        "ppsd_dimension": "process",  "motivation": "lost_value",
        "direction": "degradation",   "intensity": "moderate",
        "temporality": "present",     "ai_confidence": "medium",
        "dc_anchor_id": "GOVERN.L2.1",
        "status": "validated",
        "analyst_note": "Matches the strategic gap identified in the data strategy review.",
    },
    {
        "description": "A centralised data catalogue is being piloted in Q1 2026 — early adoption by 3 departments suggests strong organisational appetite for data provisioning improvements.",
        "ppsd_dimension": "data",     "motivation": "opportunity",
        "direction": "reinforcement", "intensity": "weak",
        "temporality": "planned",     "ai_confidence": "medium",
        "dc_anchor_id": "BUILD.L2.2",
        "status": "proposed",
        "analyst_note": "",
    },
    {
        "description": "The governance committee meets quarterly but lacks decision-making authority on cross-BU data issues — escalation paths are informal and slow.",
        "ppsd_dimension": "process",  "motivation": "constraint",
        "direction": "degradation",   "intensity": "moderate",
        "temporality": "present",     "ai_confidence": "high",
        "dc_anchor_id": "GOVERN.L2.2.L3.1",
        "status": "validated",
        "analyst_note": "Recurring theme in all stakeholder interviews.",
    },
]

_GLOSSARY_TERMS = [
    {
        "term": "Data Steward",
        "definition": "An individual accountable for the quality, integrity, and appropriate use of data assets within a defined domain. The data steward acts as the operational liaison between data governance bodies and data users.",
        "domain": "Governance",
    },
    {
        "term": "Data Capability",
        "definition": "A sub-system of the organisation that combines people, process, system and data assets to produce a repeatable data-related outcome. Data Capabilities are the core analytical unit of the DOM framework.",
        "domain": "DOM Framework",
    },
    {
        "term": "Signal",
        "definition": "A structured observation extracted from a document that indicates a real or potential change in the organisation's ability to operate a Data Capability.",
        "domain": "DOM Framework",
    },
    {
        "term": "ETL",
        "definition": "Extract, Transform, Load — a data integration pattern where data is extracted from source systems, transformed to meet target schema requirements, and loaded into a destination store.",
        "domain": "Data Engineering",
    },
    {
        "term": "Decision Case",
        "definition": "A structured governance record that captures a trigger signal, a causal analysis, one or more evaluated options, and the validated decision with its execution plan. The core artefact of the DOM-DL Decision Layer.",
        "domain": "DOM Framework",
    },
]


# ── Helpers ───────────────────────────────────────────────────────────────────


def _demo_times(day) -> dict:
    from core.temporal import observed_on
    return {**observed_on(day), "valid_source": "document_date"}

def _make_node(db, project_id, level, name, user_id):
    from core.models import ProjectNode
    existing = db.query(ProjectNode).filter(
        ProjectNode.project_id == project_id,
        ProjectNode.level == level,
        ProjectNode.name == name,
    ).first()
    if existing:
        return existing
    n = ProjectNode(
        project_id=project_id, level=level, name=name,
        status="validated",
    )
    db.add(n)
    db.flush()
    return n


def _make_edge(db, project_id, src_type, src_id, tgt_type, tgt_id, matrix_type, **kw):
    from core.models import ProjectEdge
    existing = db.query(ProjectEdge).filter(
        ProjectEdge.project_id == project_id,
        ProjectEdge.source_id == str(src_id),
        ProjectEdge.target_id == str(tgt_id),
    ).first()
    if existing:
        return existing
    e = ProjectEdge(
        project_id=project_id,
        source_type=src_type, source_id=str(src_id),
        target_type=tgt_type, target_id=str(tgt_id),
        matrix_type=matrix_type, **kw,
    )
    db.add(e)
    db.flush()
    return e


# Demo projects created before 25 Dec 2026 carried short level codes no screen reads.
_LEVELS = {"BT": "business_target", "CC": "critical_capability", "BP": "business_process", "RE": "realization"}


def _repair_levels(db, project_id: int) -> None:
    from core.models import ProjectNode
    for short, level in _LEVELS.items():
        db.query(ProjectNode).filter(ProjectNode.project_id == project_id, ProjectNode.level == short).update(
            {ProjectNode.level: level}, synchronize_session=False)
    db.commit()


def _seed_demo_project(db: Session, user_id: int, display_name: str) -> dict:
    """
    Create (or locate) the demo project for a user.

    Returns {"project_id": int, "created": bool}.
    """
    from core.models import (
        Project, ProjectMember, DOMActivation, DOMNode,
        CollectionRun, AnalysisRun, Signal,
        GlossaryTerm, GlossaryDefinition, ProjectGlossaryDomain,
    )
    now = utcnow()

    # ── Idempotency check ─────────────────────────────────────────────────────
    existing = db.query(Project).filter(
        Project.owner_id == user_id,
        Project.description.like(f"%{DEMO_PROJECT_MARKER}%"),
    ).first()
    if existing:
        _repair_levels(db, existing.id)
        return {"project_id": existing.id, "created": False}

    # ── Create project ────────────────────────────────────────────────────────
    proj = Project(
        tenant_id     = "default",
        name          = "Datacom Group — Demo Project",
        client        = "Datacom Group",
        description   = (
            f"Pre-populated demo project for {display_name}. "
            f"Contains sample signals, glossary terms, and a baseline "
            f"collection run so you can explore STRADA without uploading documents. "
            f"{DEMO_PROJECT_MARKER}"
        ),
        version_label = "Demo v1.0",
        owner_id      = user_id,
    )
    db.add(proj)
    db.flush()
    pid = proj.id

    # ── Membership ────────────────────────────────────────────────────────────
    db.add(ProjectMember(
        project_id=pid, user_id=user_id, role="admin", granted_by=user_id,
    ))
    db.flush()

    # ── DC activations ────────────────────────────────────────────────────────
    for dc_id, _label in _DEMO_DCS:
        node = db.query(DOMNode).filter(DOMNode.id == dc_id).first()
        if not node:
            logger.warning("Demo seed: DC not in taxonomy, skipping: %s", dc_id)
            continue
        db.add(DOMActivation(
            project_id=pid, dom_node_id=dc_id, active=True, driver="baseline",
        ))
    db.flush()

    # ── Nodes ─────────────────────────────────────────────────────────────────
    bts = [_make_node(db, pid, "business_target", n, user_id) for n in _BUSINESS_TARGETS]
    ccs = [_make_node(db, pid, "critical_capability", n, user_id) for n in _CRITICAL_CAPABILITIES]
    bps = [_make_node(db, pid, "business_process", n, user_id) for n in _BUSINESS_PROCESSES]
    res = [_make_node(db, pid, "realization", n, user_id) for n in _REALIZATIONS]

    # ── Edges ─────────────────────────────────────────────────────────────────
    _make_edge(db, pid, "project_node", bts[0].id, "project_node", ccs[0].id, "IMP", impact="critical")
    _make_edge(db, pid, "project_node", bts[0].id, "project_node", ccs[1].id, "IMP", impact="highly_significant")
    _make_edge(db, pid, "project_node", bts[1].id, "project_node", ccs[0].id, "IMP", impact="critical")
    _make_edge(db, pid, "project_node", bts[2].id, "project_node", ccs[2].id, "IMP", impact="significant")

    _make_edge(db, pid, "project_node", ccs[0].id, "project_node", bps[0].id, "ICT",
               impact="critical", current_level="basic", target_level="on_par")
    _make_edge(db, pid, "project_node", ccs[0].id, "project_node", bps[1].id, "ICT",
               impact="highly_significant", current_level="on_par", target_level="leading")
    _make_edge(db, pid, "project_node", ccs[1].id, "project_node", bps[2].id, "ICT",
               impact="significant", current_level="basic", target_level="on_par")

    _make_edge(db, pid, "project_node", bps[0].id, "dom_node",
               "GOVERN.L2.2.L3.3", "ICT",
               impact="critical", current_level="basic", target_level="on_par")
    _make_edge(db, pid, "project_node", bps[1].id, "dom_node",
               "MANAGE.L2.4.L3.2", "ICT",
               impact="highly_significant", current_level="basic", target_level="leading")
    _make_edge(db, pid, "project_node", bps[2].id, "dom_node",
               "BUILD.L2.1", "ICT",
               impact="critical", current_level="basic", target_level="on_par")

    _make_edge(db, pid, "project_node", bps[2].id, "dom_node",
               "RUN.L2.1.L3.1", "ICT",
               impact="significant", current_level="basic", target_level="on_par")

    _make_edge(db, pid, "dom_node", "GOVERN.L2.1",
               "project_node", res[0].id, "IDF", impact="critical", fulfillment="25")
    _make_edge(db, pid, "dom_node", "BUILD.L2.1",
               "project_node", res[1].id, "IDF", impact="critical", fulfillment="50")
    _make_edge(db, pid, "dom_node", "GOVERN.L2.2.L3.3",
               "project_node", res[2].id, "IDF", impact="significant", fulfillment="25")

    # ── CollectionRun + AnalysisRun ───────────────────────────────────────────
    cr = CollectionRun(
        project_id=pid, period_label="Baseline — Demo",
        run_type="baseline", status="closed", is_baseline=True,
        description="Pre-seeded baseline run for the demo project.",
        created_by=user_id,
        closed_at=now - timedelta(days=14),
    )
    db.add(cr)
    db.flush()

    ar = AnalysisRun(
        project_id=pid, collection_run_id=cr.id,
        run_number=1,
        status="completed", document_count=3, passage_count=24,
        signals_created=len(_SIGNALS),
        created_at=now - timedelta(days=15),
        launched_by=user_id,
    )
    db.add(ar)
    db.flush()

    # ── Signals ───────────────────────────────────────────────────────────────
    for s in _SIGNALS:
        db.add(Signal(
            project_id=pid, analysis_run_id=ar.id,
            collection_run_id=cr.id,
            description=s["description"],
            ppsd_dimension=s["ppsd_dimension"],
            motivation=s["motivation"],
            direction=s["direction"],
            intensity=s.get("intensity"),
            temporality=s["temporality"],
            ai_confidence=s["ai_confidence"],
            dc_anchor_id=s["dc_anchor_id"],
            status=s["status"],
            analyst_note=s.get("analyst_note", ""),
            temporal_status="active",
            # Demo: the documents were "written" the day of the demo run and speak of that day.
            **_demo_times(now - timedelta(days=15)),
            reviewed_by=str(user_id) if s["status"] == "validated" else None,
            reviewed_at=now - timedelta(days=10) if s["status"] == "validated" else None,
        ))

    # ── Glossary ──────────────────────────────────────────────────────────────
    # GlossaryTerm is global (tenant-scoped, not project-scoped).
    # Activate the domains used by demo terms so they appear in this project.
    demo_domains = {spec["domain"] for spec in _GLOSSARY_TERMS}
    for domain in demo_domains:
        exists = db.query(ProjectGlossaryDomain).filter_by(
            project_id=pid, domain=domain
        ).first()
        if not exists:
            db.add(ProjectGlossaryDomain(
                project_id=pid, domain=domain, activated_by=user_id,
            ))
    db.flush()

    for spec in _GLOSSARY_TERMS:
        # Check for existing term in this tenant+domain to avoid duplicates
        existing_term = db.query(GlossaryTerm).filter_by(
            tenant_id="default", domain=spec["domain"], term=spec["term"],
        ).first()
        if existing_term:
            term = existing_term
        else:
            term = GlossaryTerm(
                tenant_id="default",
                term=spec["term"], status="validated",
                domain=spec["domain"], created_by=user_id,
            )
            db.add(term)
            db.flush()
            db.add(GlossaryDefinition(
                term_id=term.id, language="en",
                definition=spec["definition"],
                updated_by=user_id,
            ))

    db.commit()
    logger.info("Demo project created: pid=%d for user_id=%d", pid, user_id)
    return {"project_id": pid, "created": True}


# ── Route ─────────────────────────────────────────────────────────────────────

@router.post("/seed-demo", response_class=JSONResponse)
def seed_demo(request: Request, db: Session = Depends(get_db)):
    """
    R-UX-5 (FR-01-01 / FR-01-04) — Create a pre-populated demo project.

    Idempotent: safe to call multiple times. Returns the existing project
    ID if a demo project was already created for this user.

    Response: {ok: true, project_id: int, created: bool, redirect: str}
    """
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"ok": False, "error": "Not authenticated"}, status_code=401)

    try:
        result = _seed_demo_project(
            db,
            user_id=user.id,
            display_name=user.display_name or user.username,
        )
        pid = result["project_id"]
        return JSONResponse({
            "ok":         True,
            "project_id": pid,
            "created":    result["created"],
            "redirect":   f"/projects/{pid}",
        })
    except Exception as exc:
        logger.error("seed_demo failed for user %d: %s", user.id, exc, exc_info=True)
        return JSONResponse(
            {"ok": False, "error": "Demo project creation failed — check server logs."},
            status_code=500,
        )


# ── FR-01-04: Demo PDF export ─────────────────────────────────────────────────

@router.get("/demo-pdf")
def demo_pdf(request: Request, db: Session = Depends(get_db)):
    """
    FR-01-04 — Generate and stream the ExCom PDF for the current user's demo project.

    If the demo project does not exist yet, creates it first (idempotent).
    Returns a PDF attachment.
    """
    from core.models import Project
    from packages.excom.services.excom_service import get_excom_payload
    from packages.excom.services.pdf_service import generate_excom_pdf

    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"ok": False, "error": "Not authenticated"}, status_code=401)

    # Locate (or create) the demo project
    demo = db.query(Project).filter(
        Project.owner_id == user.id,
        Project.description.like(f"%{DEMO_PROJECT_MARKER}%"),
    ).first()

    if not demo:
        try:
            result = _seed_demo_project(
                db,
                user_id=user.id,
                display_name=user.display_name or user.username,
            )
            demo = db.query(Project).filter(Project.id == result["project_id"]).first()
        except Exception as exc:
            logger.error("demo_pdf: seed failed for user %d: %s", user.id, exc, exc_info=True)
            return JSONResponse(
                {"ok": False, "error": "Could not create demo project."},
                status_code=500,
            )

    if not demo:
        return JSONResponse({"ok": False, "error": "Demo project not found."}, status_code=404)

    try:
        payload = get_excom_payload(db, project_id=demo.id)
        pdf_bytes = generate_excom_pdf(payload)
    except Exception as exc:
        logger.error("demo_pdf: PDF generation failed for project %d: %s", demo.id, exc, exc_info=True)
        return JSONResponse(
            {"ok": False, "error": "PDF generation failed — check server logs."},
            status_code=500,
        )

    safe_name = "".join(
        c if c.isalnum() or c in "-_ " else "_"
        for c in demo.name
    ).strip()[:40]

    return FastAPIResponse(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="STRADA_Demo_{safe_name}.pdf"',
        },
    )
