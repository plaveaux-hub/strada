"""
seeds/training_seed.py — STRADA Training Dataset
=================================================

Creates a self-contained training environment with:
  - 4 users covering every STRADA role
  - 1 project (Datacom Group — generic / neutral)
  - ~25 entities across all major modules

Usage:
    python seeds/training_seed.py [--reset]

    --reset : drop and recreate training data (users + project)
              WARNING: deletes any existing data for the training accounts

Prerequisites:
    - App database already initialised (run the app once first)
    - PYTHONPATH set to the project root (or run from project root)

Credentials created:
    admin.strada  / Training2026!   (STRADA global admin)
    admin.projet  / Training2026!   (project admin)
    analyst.demo  / Training2026!   (analyst)
    reader.demo   / Training2026!   (reader / readonly)
    semantic.demo / Training2026!   (semantic engineer)
"""

import sys
import os
import argparse
import logging
from datetime import datetime, timedelta

# Ensure project root is on path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

logging.basicConfig(level=logging.INFO, format="%(levelname)s  %(message)s")
log = logging.getLogger("training_seed")

# ── DOM nodes used in the training project ────────────────────────────────────

TRAINING_DCS = [
    ("GOVERN.L2.1",           "Data Strategy & Direction"),
    ("GOVERN.L2.2",         "Data Governance & Oversight"),
    ("GOVERN.L2.2.L3.1", "Governance Framework & Decision Rights"),
    ("GOVERN.L2.2.L3.3",      "Ownership & Stewardship"),
    ("MANAGE.L2.1",        "Data Economics & Performance"),
    ("MANAGE.L2.4.L3.2",           "Data Quality Management"),
    ("BUILD.L2.1",                    "Data Integration & Ingestion"),
    ("BUILD.L2.2",                 "Data Platform & Storage"),
    ("RUN.L2.1.L3.1",                 "Business Intelligence & Reporting Delivery"),
]

# ── Seed content ──────────────────────────────────────────────────────────────

USERS = [
    {
        "username":     "admin.strada",
        "display_name": "Alex Strada (Admin)",
        "password":     "Training2026!",
        "role":         "admin",
        "theme":        "dark",
    },
    {
        "username":     "admin.projet",
        "display_name": "Marie Dupont (Project Admin)",
        "password":     "Training2026!",
        "role":         "analyst",   # global role; project role = admin
        "theme":        "light",
    },
    {
        "username":     "analyst.demo",
        "display_name": "Julien Leroi (Analyst)",
        "password":     "Training2026!",
        "role":         "analyst",
        "theme":        "dark",
    },
    {
        "username":     "semantic.demo",
        "display_name": "Nadia Benali (Semantic Engineer)",
        "password":     "Training2026!",
        "role":         "semantic_engineer",
        "theme":        "light",
    },
    {
        "username":     "reader.demo",
        "display_name": "Sophie Martin (Reader)",
        "password":     "Training2026!",
        "role":         "viewer",
        "theme":        "light",
    },
]

PROJECT = {
    "name":          "Datacom Group — Data Transformation",
    "client":        "Datacom Group",
    "description": (
        "Training project for the STRADA Data Operating Model assessment. "
        "Datacom Group is a fictional mid-size enterprise undergoing a data "
        "transformation programme. This project covers the initial baseline "
        "assessment and first incremental review."
    ),
    "version_label": "v1.0 — Training",
}

BUSINESS_TARGETS = [
    "Accelerate time-to-insight for commercial decisions",
    "Achieve regulatory data compliance by Q4",
    "Reduce data duplication costs by 30%",
]

CRITICAL_CAPABILITIES = [
    "Trusted and governed data assets",
    "Real-time data availability for operations",
    "Data-driven decision culture",
]

BUSINESS_PROCESSES = [
    "Customer data onboarding",
    "Financial reporting consolidation",
    "Operational analytics delivery",
]

REALIZATIONS = [
    "Data Governance Programme",
    "Unified Data Platform initiative",
    "Data Literacy training campaign",
]

SIGNALS = [
    {
        "description": "The data governance charter was signed by the ExCom but ownership accountabilities remain unclear at operational level — stewards have not been formally designated across business units.",
        "ppsd_dimension": "people",
        "motivation": "risk",
        "direction": "degradation",
        "intensity": "strong",
        "temporality": "present",
        "ai_confidence": "high",
        "dc_anchor_id": "GOVERN.L2.2.L3.3",
        "status": "validated",
        "analyst_note": "Confirmed by interviews with 3 BU heads — stewardship roles exist on paper only.",
    },
    {
        "description": "The data quality monitoring process was recently automated using a commercial DQ tool, reducing manual checking effort by 60% on critical financial datasets.",
        "ppsd_dimension": "process",
        "motivation": "value_capture",
        "direction": "reinforcement",
        "intensity": "moderate",
        "temporality": "past",
        "ai_confidence": "high",
        "dc_anchor_id": "MANAGE.L2.4.L3.2",
        "status": "validated",
        "analyst_note": "Source: CIO presentation Q3 2025.",
    },
    {
        "description": "Legacy ETL pipelines are running on end-of-life infrastructure — vendor support ends in 6 months, creating a critical risk for data transport continuity.",
        "ppsd_dimension": "system",
        "motivation": "risk",
        "direction": "degradation",
        "intensity": "strong",
        "temporality": "present",
        "ai_confidence": "high",
        "dc_anchor_id": "BUILD.L2.1",
        "status": "validated",
        "analyst_note": "Vendor EOL confirmed. Migration budget not yet approved.",
    },
    {
        "description": "No formal data valuation framework exists — investment decisions for data initiatives are made without quantitative ROI assessment.",
        "ppsd_dimension": "process",
        "motivation": "lost_value",
        "direction": "degradation",
        "intensity": "moderate",
        "temporality": "present",
        "ai_confidence": "medium",
        "dc_anchor_id": "GOVERN.L2.1",
        "status": "validated",
        "analyst_note": "Validated. Matches the strategic gap identified in the data strategy review.",
    },
    {
        "description": "A centralised data catalogue is being piloted in Q1 2026 — early adoption by 3 departments suggests strong organisational appetite for data provisioning improvements.",
        "ppsd_dimension": "data",
        "motivation": "opportunity",
        "direction": "reinforcement",
        "intensity": "weak",
        "temporality": "planned",
        "ai_confidence": "medium",
        "dc_anchor_id": "BUILD.L2.2",
        "status": "proposed",
        "analyst_note": "",
    },
    {
        "description": "The governance committee meets quarterly but lacks decision-making authority on cross-BU data issues — escalation paths are informal and slow.",
        "ppsd_dimension": "process",
        "motivation": "constraint",
        "direction": "degradation",
        "intensity": "moderate",
        "temporality": "present",
        "ai_confidence": "high",
        "dc_anchor_id": "GOVERN.L2.2.L3.1",
        "status": "validated",
        "analyst_note": "Recurring theme in all stakeholder interviews.",
    },
]

GLOSSARY_TERMS = [
    {
        "term": "Data Steward",
        "definition_text": "An individual accountable for the quality, integrity, and appropriate use of data assets within a defined domain. The data steward acts as the operational liaison between data governance bodies and data users.",
        "domain": "Governance",
        "status": "validated",
    },
    {
        "term": "Data Capability",
        "definition_text": "A sub-system of the organisation that combines people, process, system and data assets to produce a repeatable data-related outcome. Data Capabilities are the core analytical unit of the DOM framework.",
        "domain": "DOM Framework",
        "status": "validated",
    },
    {
        "term": "Signal",
        "definition_text": "A structured observation extracted from a document that indicates a real or potential change in the organisation's ability to operate a Data Capability. Signals are the primary output of the STRADA corpus analysis pipeline.",
        "domain": "DOM Framework",
        "status": "validated",
    },
    {
        "term": "Data Quality Dimension",
        "definition_text": "A measurable attribute of data quality such as completeness, accuracy, timeliness, consistency, or uniqueness. Each dimension is assessed independently against defined thresholds.",
        "domain": "Data Management",
        "status": "validated",
    },
    {
        "term": "ETL",
        "definition_text": "Extract, Transform, Load — a data integration pattern where data is extracted from source systems, transformed to meet target schema requirements, and loaded into a destination store such as a data warehouse.",
        "domain": "Data Engineering",
        "status": "validated",
    },
]

COLLECTION_RUN = {
    "label": "Baseline — Q4 2025",
    "run_type": "baseline",
    "status": "closed",
    "is_baseline": True,
    "description": "Initial baseline assessment covering governance and data management capabilities.",
}


# ── DB operations ─────────────────────────────────────────────────────────────

def _get_db():
    from core.database import SessionLocal
    return SessionLocal()


def _hash(password: str) -> str:
    from packages.core.auth.passwords import hash_password
    return hash_password(password)


def _reset_training_data(db):
    """Remove existing training users and their project if --reset was passed."""
    from core.models import User, Project
    usernames = [u["username"] for u in USERS]
    existing = db.query(User).filter(User.username.in_(usernames)).all()
    if not existing:
        log.info("No existing training data to reset.")
        return
    user_ids = [u.id for u in existing]
    # Find training project by name
    proj = db.query(Project).filter(Project.name == PROJECT["name"]).first()
    if proj:
        from packages.projects.services.project_service import delete_project
        name = proj.name
        delete_project(db, proj)                     # generic cascade over every project table
        db.commit()
        log.info("Deleted project: %s", name)
    for u in existing:
        try:
            db.delete(u)
            db.commit()
            log.info("Deleted user: %s", u.username)
        except Exception as exc:                    # still referenced elsewhere: keep the account
            db.rollback()
            log.warning("User %s kept (still referenced: %s)", u.username, type(exc).__name__)


def _create_users(db) -> dict:
    """Create the 4 training users. Returns {username: user_obj}."""
    from core.models import User
    created = {}
    for spec in USERS:
        existing = db.query(User).filter(User.username == spec["username"]).first()
        if existing:
            log.info("User exists, skipping: %s", spec["username"])
            created[spec["username"]] = existing
            continue
        user = User(
            username     = spec["username"],
            display_name = spec["display_name"],
            password_hash= _hash(spec["password"]),
            role         = spec["role"],
            theme        = spec["theme"],
            active       = True,
        )
        db.add(user)
        db.flush()
        created[spec["username"]] = user
        log.info("Created user: %s (%s)", spec["username"], spec["role"])
    db.commit()
    return created


def _create_project(db, owner_id: int):
    """Create the training project."""
    from core.models import Project
    existing = db.query(Project).filter(Project.name == PROJECT["name"]).first()
    if existing:
        log.info("Project exists, skipping: %s", PROJECT["name"])
        return existing
    proj = Project(
        tenant_id    = "default",
        name         = PROJECT["name"],
        client       = PROJECT["client"],
        description  = PROJECT["description"],
        version_label= PROJECT["version_label"],
        owner_id     = owner_id,
    )
    db.add(proj)
    db.flush()
    db.commit()
    log.info("Created project: %s (id=%d)", proj.name, proj.id)
    return proj


def _add_members(db, project_id: int, users: dict):
    """Add all 5 users to the project with appropriate roles."""
    from core.models import ProjectMember
    role_map = {
        "admin.strada":  "admin",
        "admin.projet":  "admin",
        "analyst.demo":  "analyst",
        "reader.demo":   "readonly",
        "semantic.demo": "semantic_engineer",
    }
    admin_id = users["admin.strada"].id
    for username, role in role_map.items():
        u = users[username]
        existing = db.query(ProjectMember).filter(
            ProjectMember.project_id == project_id,
            ProjectMember.user_id == u.id,
        ).first()
        if existing:
            continue
        m = ProjectMember(
            project_id = project_id,
            user_id    = u.id,
            role       = role,
            granted_by = admin_id,
        )
        db.add(m)
        log.info("  Member: %s → %s", username, role)
    db.commit()


def _activate_dcs(db, project_id: int, admin_id: int):
    """Activate a subset of DOM DCs for the training project."""
    from core.models import DOMActivation, DOMNode
    for dc_id, dc_label in TRAINING_DCS:
        # Verify DC exists in taxonomy
        node = db.query(DOMNode).filter(DOMNode.id == dc_id).first()
        if not node:
            log.warning("  DC not found in taxonomy, skipping: %s", dc_id)
            continue
        existing = db.query(DOMActivation).filter(
            DOMActivation.project_id == project_id,
            DOMActivation.dom_node_id == dc_id,
        ).first()
        if existing:
            continue
        act = DOMActivation(
            project_id  = project_id,
            dom_node_id = dc_id,
            active      = True,
            driver      = "baseline",
        )
        db.add(act)
        log.info("  Activated DC: %s", dc_label)
    db.commit()


def _create_nodes(db, project_id: int, admin_id: int) -> dict:
    """Create BT, CC, BP, RE nodes. Returns {level: [node_obj]}."""
    from core.models import ProjectNode
    created = {"BT": [], "CC": [], "BP": [], "RE": []}

    def _make(level, name, parent_id=None):
        existing = db.query(ProjectNode).filter(
            ProjectNode.project_id == project_id,
            ProjectNode.level == level,
            ProjectNode.name == name,
        ).first()
        if existing:
            return existing
        n = ProjectNode(
            project_id = project_id,
            level      = level,
            name       = name,
            status     = "validated",
            parent_id  = parent_id,
        )
        db.add(n)
        db.flush()
        return n

    for name in BUSINESS_TARGETS:
        created["BT"].append(_make("business_target", name))
    for name in CRITICAL_CAPABILITIES:
        created["CC"].append(_make("critical_capability", name))
    for name in BUSINESS_PROCESSES:
        created["BP"].append(_make("business_process", name))
    for name in REALIZATIONS:
        created["RE"].append(_make("realization", name))

    db.commit()
    log.info("  Nodes: %d BT, %d CC, %d BP, %d RE",
             len(created["BT"]), len(created["CC"]),
             len(created["BP"]), len(created["RE"]))
    return created


def _create_edges(db, project_id: int, nodes: dict):
    """Create a minimal but coherent set of matrix edges."""
    from core.models import ProjectEdge

    def _edge(src_type, src_id, tgt_type, tgt_id, matrix_type, **kwargs):
        src_id_s = str(src_id)
        tgt_id_s = str(tgt_id)
        existing = db.query(ProjectEdge).filter(
            ProjectEdge.project_id == project_id,
            ProjectEdge.source_id == src_id_s,
            ProjectEdge.target_id == tgt_id_s,
        ).first()
        if existing:
            return existing
        e = ProjectEdge(
            project_id  = project_id,
            source_type = src_type,
            source_id   = src_id_s,
            target_type = tgt_type,
            target_id   = tgt_id_s,
            matrix_type = matrix_type,
            **kwargs,
        )
        db.add(e)
        db.flush()
        return e

    bts = nodes["BT"]
    ccs = nodes["CC"]
    bps = nodes["BP"]

    # BT → CC (IMP)
    _edge("project_node", bts[0].id, "project_node", ccs[0].id, "IMP", impact="critical")
    _edge("project_node", bts[0].id, "project_node", ccs[1].id, "IMP", impact="highly_significant")
    _edge("project_node", bts[1].id, "project_node", ccs[0].id, "IMP", impact="critical")
    _edge("project_node", bts[2].id, "project_node", ccs[2].id, "IMP", impact="significant")

    # CC → BP (ICT)
    _edge("project_node", ccs[0].id, "project_node", bps[0].id, "ICT",
          impact="critical", current_level="basic", target_level="on_par")
    _edge("project_node", ccs[0].id, "project_node", bps[1].id, "ICT",
          impact="highly_significant", current_level="on_par", target_level="leading")
    _edge("project_node", ccs[1].id, "project_node", bps[2].id, "ICT",
          impact="significant", current_level="basic", target_level="on_par")

    # BP → DC (ICT) — using activated DCs
    _edge("project_node", bps[0].id, "dom_node", "GOVERN.L2.2.L3.3", "ICT",
          impact="critical", current_level="basic", target_level="on_par")
    _edge("project_node", bps[1].id, "dom_node", "MANAGE.L2.4.L3.2", "ICT",
          impact="highly_significant", current_level="basic", target_level="leading")
    _edge("project_node", bps[2].id, "dom_node", "BUILD.L2.1", "ICT",
          impact="critical", current_level="basic", target_level="on_par")
    _edge("project_node", bps[0].id, "dom_node", "GOVERN.L2.2.L3.1", "ICT",
          impact="significant", current_level="basic", target_level="on_par")
    _edge("project_node", bps[2].id, "dom_node", "RUN.L2.1.L3.1", "ICT",
          impact="significant", current_level="basic", target_level="on_par")

    # DC → RE (IDF)
    res = nodes["RE"]
    _edge("dom_node", "GOVERN.L2.1", "project_node", res[0].id, "IDF",
          impact="critical", fulfillment="25")
    _edge("dom_node", "BUILD.L2.1", "project_node", res[1].id, "IDF",
          impact="critical", fulfillment="50")
    _edge("dom_node", "GOVERN.L2.2", "project_node", res[0].id, "IDF",
          impact="highly_significant", fulfillment="25")

    db.commit()
    log.info("  Edges created")


def _create_collection_run(db, project_id: int, admin_id: int):
    """Create a closed baseline CollectionRun."""
    from core.models import CollectionRun
    existing = db.query(CollectionRun).filter(
        CollectionRun.project_id == project_id,
        CollectionRun.period_label == COLLECTION_RUN["label"],
    ).first()
    if existing:
        return existing
    cr = CollectionRun(
        project_id  = project_id,
        period_label= COLLECTION_RUN["label"],
        run_type    = COLLECTION_RUN["run_type"],
        status      = COLLECTION_RUN["status"],
        is_baseline = COLLECTION_RUN["is_baseline"],
        description = COLLECTION_RUN["description"],
        created_by  = admin_id,
        closed_at   = datetime.utcnow() - timedelta(days=30),
    )
    db.add(cr)
    db.flush()
    db.commit()
    log.info("  CollectionRun: %s (id=%d)", cr.period_label, cr.id)
    return cr


def _create_analysis_run(db, project_id: int, admin_id: int, cr_id: int):
    """Create a completed AnalysisRun linked to the CollectionRun."""
    from core.models import AnalysisRun
    existing = db.query(AnalysisRun).filter(
        AnalysisRun.project_id == project_id,
    ).first()
    if existing:
        return existing
    ar = AnalysisRun(
        project_id       = project_id,
        collection_run_id= cr_id,
        status           = "completed",
        run_number       = 1,
        document_count   = 3,
        passage_count    = 24,
        signals_created  = len(SIGNALS),
        created_at       = datetime.utcnow() - timedelta(days=31),
        launched_by      = admin_id,
    )
    db.add(ar)
    db.flush()
    db.commit()
    log.info("  AnalysisRun: id=%d", ar.id)
    return ar


def _create_signals(db, project_id: int, admin_id: int, ar_id: int, cr_id: int = None):
    """Create training signals."""
    from core.models import Signal
    count = db.query(Signal).filter(Signal.project_id == project_id).count()
    if count >= len(SIGNALS):
        log.info("  Signals already exist, skipping")
        return
    for s in SIGNALS:
        sig = Signal(
            project_id      = project_id,
            analysis_run_id = ar_id,
            collection_run_id = cr_id,
            description     = s["description"],
            ppsd_dimension  = s["ppsd_dimension"],
            motivation      = s["motivation"],
            direction       = s["direction"],
            intensity       = s.get("intensity"),
            temporality     = s["temporality"],
            ai_confidence   = s["ai_confidence"],
            dc_anchor_id    = s["dc_anchor_id"],
            status          = s["status"],
            analyst_note    = s.get("analyst_note", ""),
            reviewed_by     = "analyst.demo" if s["status"] == "validated" else None,
            reviewed_at     = datetime.utcnow() - timedelta(days=25) if s["status"] == "validated" else None,
        )
        db.add(sig)
    db.commit()
    log.info("  Signals: %d created", len(SIGNALS))


def _create_glossary(db, project_id: int, admin_id: int):
    """Create training glossary terms (shared glossary, activated for the project by domain), as the demo seed does."""
    from core.models import GlossaryTerm, GlossaryDefinition, ProjectGlossaryDomain
    for domain in {spec["domain"] for spec in GLOSSARY_TERMS}:
        if not db.query(ProjectGlossaryDomain).filter_by(project_id=project_id, domain=domain).first():
            db.add(ProjectGlossaryDomain(project_id=project_id, domain=domain, activated_by=admin_id))
    db.flush()
    created = 0
    for spec in GLOSSARY_TERMS:
        existing = db.query(GlossaryTerm).filter_by(tenant_id="default", domain=spec["domain"],
                                                    term=spec["term"]).first()
        if existing:
            continue
        term = GlossaryTerm(tenant_id="default", term=spec["term"], status=spec["status"],
                            domain=spec["domain"], created_by=admin_id)
        db.add(term)
        db.flush()
        db.add(GlossaryDefinition(term_id=term.id, language="en", definition=spec["definition_text"],
                                  updated_by=admin_id))
        created += 1
    db.commit()
    log.info("  Glossary: %d terms created", created)


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="STRADA training seed")
    parser.add_argument("--reset", action="store_true",
                        help="Delete existing training data before seeding")
    args = parser.parse_args()

    db = _get_db()
    try:
        if args.reset:
            log.info("=== RESET: removing existing training data ===")
            _reset_training_data(db)

        log.info("=== Creating training users ===")
        users = _create_users(db)
        admin = users["admin.strada"]

        log.info("=== Creating project ===")
        project = _create_project(db, owner_id=admin.id)
        pid = project.id

        log.info("=== Adding project members ===")
        _add_members(db, pid, users)

        log.info("=== Activating DOM Data Capabilities ===")
        _activate_dcs(db, pid, admin.id)

        log.info("=== Creating BT / CC / BP / RE nodes ===")
        nodes = _create_nodes(db, pid, admin.id)

        log.info("=== Creating matrix edges ===")
        _create_edges(db, pid, nodes)

        log.info("=== Creating CollectionRun ===")
        cr = _create_collection_run(db, pid, admin.id)

        log.info("=== Creating AnalysisRun ===")
        ar = _create_analysis_run(db, pid, admin.id, cr.id)

        log.info("=== Creating Signals ===")
        _create_signals(db, pid, admin.id, ar.id, cr.id)

        log.info("=== Creating Glossary terms ===")
        _create_glossary(db, pid, admin.id)

        log.info("")
        log.info("✓ Training seed complete — project id=%d", pid)
        log.info("")
        log.info("Credentials:")
        log.info("  admin.strada / Training2026!   (STRADA admin)")
        log.info("  admin.projet / Training2026!   (project admin)")
        log.info("  analyst.demo / Training2026!   (analyst)")
        log.info("  reader.demo  / Training2026!   (reader)")
        log.info("  semantic.demo / Training2026!  (semantic engineer)")
        log.info("")
        log.info("Training guides:")
        log.info("  http://localhost:8000/training/")

    finally:
        db.close()


if __name__ == "__main__":
    main()
