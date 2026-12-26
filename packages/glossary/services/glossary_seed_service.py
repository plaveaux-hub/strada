"""
glossary_seed_service.py — FR-01-02: DOM glossary seed from OWL taxonomy.

Derives glossary terms directly from dom-v2_1-complete.owl — single source of truth.
Idempotent: safe to call multiple times, never creates duplicates.

Seeded term categories:
    1. DC taxonomy nodes (MANAGE/GOVERN/SECURE/ARCHITECT/BUILD/USE — L1/L2/L3)
    2. DOM structural concepts (PPSD dimensions, DO Cycle states, commitment levels,
       signal motivation types) — from supplementary JSON since not in OWL
    3. DOM level labels (BT, CC, BP, DC, RE)

Called from:
    - Project creation wizard (if checkbox checked)
    - Server startup (for existing projects without DOM glossary)
    - Project ZIP import (after import completes)
"""

from __future__ import annotations

import logging
from typing import Optional

from sqlalchemy.orm import Session

logger = logging.getLogger("strada.glossary_seed")

# ── Supplementary concepts not in OWL ────────────────────────────────────────
# These are STRADA-specific operational concepts that complement the OWL taxonomy.

_SUPPLEMENTARY_TERMS: list[dict] = [
    # DOM levels
    {
        "term": "Business Target", "abbreviation": "BT",
        "term_type": "concept",
        "def_en": "Strategic objective the organisation must achieve. Top level of the STRADA alignment chain. Business Targets drive the selection and prioritisation of Critical Capabilities.",
        "def_fr": "Objectif stratégique que l'organisation doit atteindre. Niveau supérieur de la chaîne d'alignement STRADA.",
    },
    {
        "term": "Critical Capability", "abbreviation": "CC",
        "term_type": "concept",
        "def_en": "Organisational capability required to reach a Business Target. Critical Capabilities translate strategy into operational requirements for Business Processes.",
        "def_fr": "Capacité organisationnelle requise pour atteindre un Business Target.",
    },
    {
        "term": "Business Process", "abbreviation": "BP",
        "term_type": "concept",
        "def_en": "Operational process that exercises a Critical Capability. Business Processes consume Data Capabilities and produce results that contribute to Critical Capabilities.",
        "def_fr": "Processus opérationnel qui exerce une Critical Capability.",
    },
    {
        "term": "Data Capability", "abbreviation": "DC",
        "term_type": "concept",
        "def_en": "Data management capability from the DOM taxonomy that supports Business Processes. On each of its four PPSD dimensions it carries a commitment level wanted by management (Leading, On Par, Basic) and a status telling whether that commitment is met.",
        "def_fr": "Capacité de gestion des données issue de la taxonomie DOM qui supporte les Business Processes.",
    },
    {
        "term": "Realization", "abbreviation": "RE",
        "term_type": "concept",
        "def_en": "Concrete initiative, tool or deliverable that implements a Data Capability. Realizations are the tangible outputs that bring Data Capabilities to life.",
        "def_fr": "Initiative concrète, outil ou livrable qui implémente une Data Capability.",
    },
    # PPSD dimensions
    {
        "term": "People (PPSD)", "abbreviation": "P",
        "term_type": "dimension",
        "def_en": "Human dimension of a Data Capability: roles, responsibilities, skills, data citizenship, and organisational structure. Assesses who owns, operates, and consumes the capability.",
        "def_fr": "Dimension humaine d'une Data Capability : rôles, responsabilités, compétences, citoyenneté data.",
    },
    {
        "term": "Process (PPSD)", "abbreviation": "P",
        "term_type": "dimension",
        "def_en": "Governance and operational dimension: frameworks, decision-making processes, compliance requirements, and workflows that control how data is managed and used.",
        "def_fr": "Dimension gouvernance et opérationnelle : cadres, processus de décision, conformité.",
    },
    {
        "term": "System (PPSD)", "abbreviation": "S",
        "term_type": "dimension",
        "def_en": "Technology dimension: architecture, platform choices, integration patterns, and tools that form the data infrastructure supporting the capability.",
        "def_fr": "Dimension technologique : architecture, plateformes, intégrations, outils.",
    },
    {
        "term": "Data (PPSD)", "abbreviation": "D",
        "term_type": "dimension",
        "def_en": "Data asset dimension: structure, ownership, governance, quality, and usage patterns of the data itself. Focuses on the data as a managed asset, not on business metrics.",
        "def_fr": "Dimension actif data : structure, propriété, gouvernance, qualité et patterns d'usage.",
    },
    # DO Cycle states
    {
        "term": "DO Cycle", "abbreviation": None,
        "term_type": "concept",
        "def_en": "Data Office progression cycle for a Data Capability. Six states from Identified to Embedded, tracking how a capability moves from awareness to full operational integration.",
        "def_fr": "Cycle de progression du Data Office pour une Data Capability. Six états d'Identifié à Embarqué.",
    },
    {
        "term": "Identified", "abbreviation": None,
        "term_type": "do_cycle_state",
        "def_en": "DO Cycle state 1/6: The Data Capability has been identified as relevant to the organisation but no formal action has been taken.",
        "def_fr": "État DO Cycle 1/6 : La Data Capability a été identifiée mais aucune action formelle n'a été prise.",
    },
    {
        "term": "Assessed", "abbreviation": None,
        "term_type": "do_cycle_state",
        "def_en": "DO Cycle state 2/6: Whether the PPSD commitments on the Data Capability are met has been formally evaluated by the Data Office.",
        "def_fr": "État DO Cycle 2/6 : La tenue des engagements PPSD a été évaluée formellement.",
    },
    {
        "term": "Planned", "abbreviation": None,
        "term_type": "do_cycle_state",
        "def_en": "DO Cycle state 3/6: A roadmap and budget allocation for improving the Data Capability have been approved.",
        "def_fr": "État DO Cycle 3/6 : Une feuille de route et un budget d'amélioration ont été approuvés.",
    },
    {
        "term": "In Progress", "abbreviation": None,
        "term_type": "do_cycle_state",
        "def_en": "DO Cycle state 4/6: Improvement initiatives for the Data Capability are actively being executed.",
        "def_fr": "État DO Cycle 4/6 : Les initiatives d'amélioration sont en cours d'exécution.",
    },
    {
        "term": "Operational", "abbreviation": None,
        "term_type": "do_cycle_state",
        "def_en": "DO Cycle state 5/6: The Data Capability is fully operational and delivering value at the commitment level wanted by management.",
        "def_fr": "État DO Cycle 5/6 : La Data Capability est pleinement opérationnelle au niveau d'engagement voulu par le management.",
    },
    {
        "term": "Embedded", "abbreviation": None,
        "term_type": "do_cycle_state",
        "def_en": "DO Cycle state 6/6: The Data Capability is embedded in standard operations and continuously improved through feedback loops.",
        "def_fr": "État DO Cycle 6/6 : La Data Capability est intégrée dans les opérations standard.",
    },
    # Commitment levels (wanted by management) and commitment statuses (whether they are met).
    # These are not maturity levels: DOM has no 1-to-5 maturity scale.
    {
        "term": "Leading (commitment level)", "abbreviation": None,
        "term_type": "commitment_level",
        "def_en": "Highest level of commitment on a Data Capability wanted by management: the organisation commits to being a reference on this capability dimension.",
        "def_fr": "Niveau d'engagement le plus élevé voulu par le management sur une Data Capability : l'organisation s'engage à être une référence sur cette dimension.",
    },
    {
        "term": "On Par (commitment level)", "abbreviation": None,
        "term_type": "commitment_level",
        "def_en": "Level of commitment on a Data Capability wanted by management: the organisation commits to meeting the standards of its market on this capability dimension, consistently.",
        "def_fr": "Niveau d'engagement voulu par le management sur une Data Capability : l'organisation s'engage à tenir les standards de son marché sur cette dimension, de façon constante.",
    },
    {
        "term": "Basic (commitment level)", "abbreviation": None,
        "term_type": "commitment_level",
        "def_en": "Lowest level of commitment on a Data Capability wanted by management: the organisation commits to the essentials on this capability dimension, and no more.",
        "def_fr": "Niveau d'engagement minimal voulu par le management sur une Data Capability : l'organisation s'engage sur l'essentiel de cette dimension, sans plus.",
    },
    {
        "term": "Absent (commitment level)", "abbreviation": None,
        "term_type": "commitment_level",
        "def_en": "No commitment: management does not commit the organisation on this capability dimension.",
        "def_fr": "Aucun engagement : le management n'engage pas l'organisation sur cette dimension.",
    },
    {
        "term": "Met (commitment status)", "abbreviation": None,
        "term_type": "commitment_status",
        "def_en": "The commitment wanted by management on this capability dimension is met today.",
        "def_fr": "L'engagement voulu par le management sur cette dimension est tenu aujourd'hui.",
    },
    {
        "term": "Partially met (commitment status)", "abbreviation": None,
        "term_type": "commitment_status",
        "def_en": "The commitment wanted by management on this capability dimension is only partly met today.",
        "def_fr": "L'engagement voulu par le management sur cette dimension n'est tenu qu'en partie aujourd'hui.",
    },
    {
        "term": "Not met (commitment status)", "abbreviation": None,
        "term_type": "commitment_status",
        "def_en": "The commitment wanted by management on this capability dimension is not met today.",
        "def_fr": "L'engagement voulu par le management sur cette dimension n'est pas tenu aujourd'hui.",
    },
    # Signal motivation types
    {
        "term": "Risk (signal motivation)", "abbreviation": None,
        "term_type": "signal_motivation",
        "def_en": "Signal motivation: the passage reveals a threat, vulnerability, or risk to a Data Capability's ability to deliver value.",
        "def_fr": "Motivation de signal : le passage révèle une menace ou un risque pour une Data Capability.",
    },
    {
        "term": "Lost Value (signal motivation)", "abbreviation": None,
        "term_type": "signal_motivation",
        "def_en": "Signal motivation: the passage reveals that value is currently being lost due to a gap or deficiency in a Data Capability.",
        "def_fr": "Motivation de signal : le passage révèle une perte de valeur due à un manque dans une Data Capability.",
    },
    {
        "term": "Value Capture (signal motivation)", "abbreviation": None,
        "term_type": "signal_motivation",
        "def_en": "Signal motivation: the passage reveals an opportunity to create or capture value through improvement of a Data Capability.",
        "def_fr": "Motivation de signal : le passage révèle une opportunité de création de valeur.",
    },
    {
        "term": "Constraint (signal motivation)", "abbreviation": None,
        "term_type": "signal_motivation",
        "def_en": "Signal motivation: the passage reveals a regulatory, contractual, or organisational constraint affecting a Data Capability.",
        "def_fr": "Motivation de signal : le passage révèle une contrainte réglementaire ou organisationnelle.",
    },
    {
        "term": "Opportunity (signal motivation)", "abbreviation": None,
        "term_type": "signal_motivation",
        "def_en": "Signal motivation: the passage reveals a strategic opportunity that could be enabled by a Data Capability.",
        "def_fr": "Motivation de signal : le passage révèle une opportunité stratégique activable par une Data Capability.",
    },
]


# ── OWL extraction ────────────────────────────────────────────────────────────

def _extract_dc_terms_from_owl(owl_path: str) -> list[dict]:
    """
    Extract DC taxonomy terms from the OWL file.
    Returns list of dicts: {id, label_en, label_fr, def_en, def_fr}
    """
    try:
        from rdflib import Graph
        from rdflib.namespace import RDFS, SKOS, RDF
    except ImportError:
        logger.warning("rdflib not available — OWL extraction skipped")
        return []

    try:
        g = Graph()
        g.parse(owl_path)
    except Exception as exc:
        logger.warning("Failed to parse OWL for glossary seed: %s", exc)
        return []

    DC_PREFIXES = ("MANAGE", "GOVERN", "SECURE", "ARCHITECT", "BUILD", "USE")

    individuals: set = set()
    for s, p, o in g.triples((None, RDF.type, None)):
        individuals.add(s)

    terms = []
    for uri in sorted(individuals):
        local = str(uri).split('#')[-1] if '#' in str(uri) else str(uri).split('/')[-1]
        if not any(local.startswith(pf) for pf in DC_PREFIXES):
            continue

        labels_en = [str(o) for s, p, o in g.triples((uri, RDFS.label, None))
                     if getattr(o, 'language', '') == 'en']
        labels_fr = [str(o) for s, p, o in g.triples((uri, RDFS.label, None))
                     if getattr(o, 'language', '') == 'fr']
        defs_en   = [str(o) for s, p, o in g.triples((uri, SKOS.definition, None))
                     if getattr(o, 'language', 'en') in ('en', '')]
        defs_fr   = [str(o) for s, p, o in g.triples((uri, SKOS.definition, None))
                     if getattr(o, 'language', '') == 'fr']

        if not labels_en:
            continue

        # Determine term_type from node level
        parts = local.split('_')
        if len(parts) == 1:
            term_type = "dom_l1"
        elif any('L2' in p for p in parts):
            term_type = "dom_l2"
        elif any('L3' in p for p in parts):
            term_type = "dom_l3"
        else:
            term_type = "concept"

        terms.append({
            "id":       local,
            "term":     labels_en[0],
            "label_fr": labels_fr[0] if labels_fr else "",
            "def_en":   defs_en[0] if defs_en else "",
            "def_fr":   defs_fr[0] if defs_fr else "",
            "term_type": term_type,
        })

    logger.info("glossary_seed: extracted %d DC terms from OWL", len(terms))
    return terms


# ── Public API ────────────────────────────────────────────────────────────────

def is_dom_glossary_seeded(db: Session, project_id: int) -> bool:
    """
    Check if the DOM glossary has already been seeded for this project.
    Uses existence of the "DOM" domain in ProjectGlossaryDomain as the marker.
    """
    from core.models import ProjectGlossaryDomain
    return db.query(ProjectGlossaryDomain).filter(
        ProjectGlossaryDomain.project_id == project_id,
        ProjectGlossaryDomain.domain == "DOM",
    ).first() is not None


def seed_glossary_from_owl(
    db: Session,
    project_id: int,
    *,
    owl_path: Optional[str] = None,
    force: bool = False,
) -> dict:
    """
    Seed the project glossary with DOM terms derived from the OWL taxonomy.

    Idempotent: checks for existing terms before creating.
    Returns {created: N, skipped: N, errors: N}.

    Args:
        db:          SQLAlchemy session
        project_id:  Target project
        owl_path:    Path to OWL file (auto-detected if None)
        force:       Re-seed even if already marked as done
    """
    from core.models import (
        ProjectGlossaryDomain, GlossaryTerm, GlossaryDefinition, Project
    )

    # Check project exists
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        logger.warning("glossary_seed: project %d not found", project_id)
        return {"created": 0, "skipped": 0, "errors": 1}

    # Idempotency check
    if not force and is_dom_glossary_seeded(db, project_id):
        logger.debug("glossary_seed: project %d already seeded — skipped", project_id)
        return {"created": 0, "skipped": 0, "errors": 0, "already_done": True}

    # Ensure DOM domain exists for this project
    dom_domain = db.query(ProjectGlossaryDomain).filter(
        ProjectGlossaryDomain.project_id == project_id,
        ProjectGlossaryDomain.domain == "DOM",
    ).first()
    if not dom_domain:
        db.add(ProjectGlossaryDomain(project_id=project_id, domain="DOM"))
        db.flush()

    # Auto-detect OWL path
    if owl_path is None:
        from packages.core.config.settings import get_config
        owl_path = get_config().owl_path

    # Extract terms from OWL
    owl_terms = _extract_dc_terms_from_owl(owl_path)

    # Build full term list: OWL terms + supplementary concepts
    all_terms = []

    for t in owl_terms:
        all_terms.append({
            "term":      t["term"],
            "domain":    "DOM",
            "term_type": t["term_type"],
            "abbreviation": None,
            "def_en":    t["def_en"],
            "def_fr":    t["def_fr"],
        })

    for t in _SUPPLEMENTARY_TERMS:
        all_terms.append({
            "term":      t["term"],
            "domain":    "DOM",
            "term_type": t["term_type"],
            "abbreviation": t.get("abbreviation"),
            "def_en":    t["def_en"],
            "def_fr":    t["def_fr"],
        })

    # Get existing terms for this domain to avoid duplicates
    existing_terms = {
        t.term.lower()
        for t in db.query(GlossaryTerm.term)
        .filter(GlossaryTerm.domain == "DOM")
        .all()
    }

    created = skipped = errors = 0

    for t in all_terms:
        term_lower = t["term"].lower()
        if term_lower in existing_terms:
            skipped += 1
            continue

        try:
            gt = GlossaryTerm(
                term          = t["term"],
                domain        = "DOM",
                term_type     = t.get("term_type", "concept"),
                abbreviation  = t.get("abbreviation"),
                status        = "validated",
            )
            db.add(gt)
            db.flush()  # get gt.id

            # EN definition
            if t.get("def_en"):
                db.add(GlossaryDefinition(
                    term_id    = gt.id,
                    language   = "en",
                    definition = t["def_en"][:500],
                ))

            # FR definition (if available)
            if t.get("def_fr"):
                db.add(GlossaryDefinition(
                    term_id    = gt.id,
                    language   = "fr",
                    definition = t["def_fr"][:500],
                ))

            existing_terms.add(term_lower)
            created += 1

        except Exception as exc:
            logger.warning("glossary_seed: failed to create term '%s': %s", t["term"], exc)
            db.rollback()
            errors += 1

    db.commit()
    logger.info(
        "glossary_seed: project %d — created=%d skipped=%d errors=%d",
        project_id, created, skipped, errors,
    )
    return {"created": created, "skipped": skipped, "errors": errors}


def seed_all_unseeded_projects(db: Session, *, owl_path: Optional[str] = None) -> dict:
    """
    Called at server startup. Seeds DOM glossary for all projects that
    have not yet been seeded. Non-blocking per-project, logs progress.

    Returns {projects_seeded: N, projects_skipped: N}.
    """
    from core.models import Project

    projects = db.query(Project).filter(Project.archived == False).all()
    seeded = skipped = 0

    for proj in projects:
        if is_dom_glossary_seeded(db, proj.id):
            skipped += 1
            continue
        result = seed_glossary_from_owl(db, proj.id, owl_path=owl_path)
        if result.get("created", 0) > 0 or result.get("already_done"):
            seeded += 1
        logger.info(
            "glossary_seed: project '%s' (#%d) — %s",
            proj.name, proj.id, result,
        )

    logger.info(
        "glossary_seed startup: %d project(s) seeded, %d already done",
        seeded, skipped,
    )
    return {"projects_seeded": seeded, "projects_skipped": skipped}
