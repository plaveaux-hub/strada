"""
Lexicon routes — JSON API for client-side highlighting (uses Glossary data).
"""

from fastapi import APIRouter, Request, Depends, Query
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session, selectinload
from typing import Optional

from core.database import get_db
from core.models import GlossaryTerm

router = APIRouter()


@router.get("/api/lexicon", response_class=JSONResponse)
def api_lexicon(request: Request, db: Session = Depends(get_db), project_id: Optional[int] = Query(default=None)):
    """Return glossary terms in lexicon format for highlighting (those of the project's vocabularies, if given)."""
    from packages.glossary.services.lexicon_service import get_lexicon
    return get_lexicon(db, project_id=project_id, framework=_framework_definitions())


@router.get("/api/glossary-tooltips", response_class=JSONResponse)
def api_glossary_tooltips(
    request: Request,
    db: Session = Depends(get_db),
    project_id: Optional[int] = Query(default=None),
):
    """
    R-UX-4 (FR-01-03): Return validated glossary terms and acronyms enriched
    with SKOS relation context for the interactive hover tooltip system.

    When project_id is provided, filters to domains active for that project.
    Falls back to all validated terms when no project_id is given.
    The same term in several sources: see packages/glossary/services/priority_service.

    Response format per term:
      {
        "id": int,
        "type": "acronym" | "vocabulary",
        "term": str,              -- the token to match in the UI
        "label": str,             -- display label (abbreviation for acronyms)
        "full_form": str,         -- full term name (for acronyms)
        "definition": str,        -- short definition (≤ 300 chars)
        "domain": str,
        "broader": [str],         -- broader SKOS terms (human-readable labels)
      }
    """
    from core.models.glossary import GlossaryRelation
    from packages.glossary.services.priority_service import for_tooltips, prioritise, project_terms

    ranked = prioritise(db, project_terms(db, project_id).filter(GlossaryTerm.status == "validated")
                        .options(selectinload(GlossaryTerm.definitions)).order_by(GlossaryTerm.term).all(),
                        300, framework=_framework_definitions())
    terms = [e.term for e in ranked]
    term_id_to_term = {t.id: t for t in terms}

    # --- fetch broader relations in one query ---
    if terms:
        term_ids = [t.id for t in terms]
        broader_rows = (
            db.query(GlossaryRelation)
            .filter(
                GlossaryRelation.source_term_id.in_(term_ids),
                GlossaryRelation.relation_type == "broader",
            )
            .all()
        )
        # map source_term_id → list of broader term labels
        broader_map: dict[int, list[str]] = {}
        for rel in broader_rows:
            obj = term_id_to_term.get(rel.target_term_id)
            label = obj.term if obj else None
            if label:
                broader_map.setdefault(rel.source_term_id, []).append(label)
    else:
        broader_map = {}

    # Best definition: prefer request language, then EN, then first available
    req_lang = request.headers.get("Accept-Language", "en")[:2].lower()
    result = []
    for token, e in for_tooltips(ranked):
        acronym = e.term.term_type == "acronym" and bool(e.term.abbreviation)
        result.append({
            "id":        e.term.id,
            "type":      "acronym" if acronym else "vocabulary",
            "term":      token,                     # the text to match in the UI
            "label":     token,
            "full_form": e.term.term if acronym else "",
            "definition": e.definition(req_lang)[0][:300],
            "domain":    e.domain,
            "broader":   broader_map.get(e.term.id, []),
        })
    return result


# R-UX-4 (FR-01-03): Static STRADA framework acronyms
# These are always available regardless of glossary content, ensuring
# DOM-specific vocabulary (PPSD, SDRI, DC, TIF, etc.) is always
# tooltip-accessible without requiring glossary population.
_DOM_ACRONYMS = [
    {"term": "DC",   "full_form": "Data Capability",         "definition": "A DOM-level data management capability assessed through 4 PPSD dimensions and governed through the DO Cycle."},
    {"term": "BT",   "full_form": "Business Target",         "definition": "Strategic objective layer — the starting point of the STRADA alignment chain (BT→CC→BP→DC→RE)."},
    {"term": "CC",   "full_form": "Critical Capability",     "definition": "Organisational capability required to reach a Business Target. Second layer of the DOM alignment chain."},
    {"term": "BP",   "full_form": "Business Process",        "definition": "Operational process layer connecting Critical Capabilities to Data Capabilities in the DOM chain."},
    {"term": "RE",   "full_form": "Realization",             "definition": "Concrete project, programme, or initiative implementing a Data Capability. Last layer of the DOM alignment chain."},
    {"term": "PPSD", "full_form": "People / Process / System / Data", "definition": "The four dimensions of a Data Capability: People (roles & skills), Process (governance), System (technology), Data (assets & quality). Each carries a commitment level wanted by management and a status telling whether it is met."},
    {"term": "SDRI", "full_form": "Strategic Data Risk Index","definition": "Composite risk score aggregating PPSD gaps, DC health scores, and SKOS mapping discounts across the active portfolio."},
    {"term": "TIF",  "full_form": "Temporal Intelligence Framework", "definition": "STRADA module for projecting how the commitment status of a DC evolves, generating chain-of-thought TIF projections from DCStateHistory."},
    {"term": "DOM",  "full_form": "Data Operating Model",    "definition": "Pascal Laveaux's framework for structured data capability governance. STRADA is its software implementation."},
    {"term": "EUF",  "full_form": "Eligibility / Usability / Feasibility", "definition": "The three-dimensional DOM-DL evaluation framework for scoring decision options."},
    {"term": "HITL", "full_form": "Human-in-the-Loop",       "definition": "DOM-DL Principle 1: no decision becomes operative without explicit human validation calibrated to impact level."},
    {"term": "RACI", "full_form": "Responsible / Accountable / Consulted / Informed", "definition": "Data citizenship matrix mapping stakeholders to Data Capabilities across the four PPSD dimensions."},
    {"term": "ExCom","full_form": "Executive Committee",     "definition": "Level 3 validation authority in the DOM-DL HITL framework. Required for strategic/systemic decisions (6+ capabilities affected)."},
    {"term": "SKOS", "full_form": "Simple Knowledge Organisation System", "definition": "W3C standard for semantic relations (broader, narrower, related) used in the STRADA glossary and inter-schema mappings."},
    {"term": "OWL",  "full_form": "Web Ontology Language",   "definition": "W3C standard used to encode the DOM taxonomy (75 DOMNodes) loaded at STRADA startup via rdflib."},
    {"term": "DO Cycle","full_form":"Data Office Cycle",     "definition": "Six-state governance cycle per DC: not_started → baseline_defined → indicators_set → impact_assessed → plan_transmitted → monitoring."},
    {"term": "KG",   "full_form": "Knowledge Graph",         "definition": "The DOM Propagation Graph: inter-DC-Anchor relations (feeds, depends_on, conditions) injected into the AI detection prompt."},
    {"term": "RAG",  "full_form": "Retrieval-Augmented Generation", "definition": "Dynamic retrieval of top-K glossary terms and DC labels before each LLM signal detection call. Backend priority: pgvector > ChromaDB > TF-IDF > keyword."},
    {"term": "LLM",  "full_form": "Large Language Model",    "definition": "AI inference engine used by STRADA (Anthropic API or a local Ollama model). Configurable per project via AppSettings llm.backend."},
    {"term": "CDO",  "full_form": "Chief Data Officer",      "definition": "Level 2 validation authority in the DOM-DL HITL framework. Accountable for portfolio/tactical decisions."},
    {"term": "ΔP",   "full_form": "Delta of Perfection",     "definition": "DOM-DL §5.5: ΔP = (Cost_optimal / Cost_sufficient) − 1. Quantifies the cost differential between the optimal and the sufficient option."},
    {"term": "IMP",  "full_form": "Impact Matrix",           "definition": "BT→CC scoring matrix (impact only). First of the four STRADA alignment matrices."},
    {"term": "ICT",  "full_form": "Importance × Contribution matrix", "definition": "Scoring matrix used for CC→BP and BP→DC: the impact of the link, where the organisation stands today (current level) and the level wanted by management (target level), each Leading, On Par or Basic and each with its justification."},
    {"term": "IDF",  "full_form": "Impact / Fulfillment matrix", "definition": "DC→RE scoring matrix: impact of the DC on the Realization, and fulfillment level of the Realization. Last alignment matrix."},
]


def _framework_definitions() -> dict:
    return {a["term"]: f"{a['full_form']} — {a['definition']}" for a in _DOM_ACRONYMS}


@router.get("/api/dom-acronyms", response_class=JSONResponse)
def api_dom_acronyms(request: Request):
    """
    R-UX-4 (FR-01-03): Return static STRADA/DOM framework acronyms for
    tooltip decoration in the UI.

    These are always available regardless of glossary population state,
    ensuring core vocabulary (PPSD, SDRI, DC, TIF, EUF, HITL…) is
    always tooltip-accessible to new users navigating the application.
    """
    return [
        {
            "id":        f"dom_{entry['term'].lower().replace(' ', '_').replace('/', '_')}",
            "type":      "acronym",
            "term":      entry["term"],
            "label":     entry["term"],
            "full_form": entry["full_form"],
            "definition": entry["definition"],
            "domain":    "DOM Framework",
            "broader":   [],
        }
        for entry in _DOM_ACRONYMS
    ]
