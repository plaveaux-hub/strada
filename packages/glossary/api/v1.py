"""
/api/v1/glossary — REST API endpoints

Follows STRADA API conventions:
- Envelope: { data, meta, links }
- Pagination: ?page=1&per_page=50&sort=term&order=asc
- Errors: { error: { code, message, details } }
"""
from core.timeutil import utcnow

from core.models import GlossaryTerm as GTerm, GlossaryRelation as GRel
from core.ai_json import safe_json_field
import math
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from packages.core.auth.api_deps import require_api_user

from ..models import GlossaryTerm, GlossaryDefinition, GLOSSARY_STATUSES
from ..services import term_service, relation_service, wikipedia_service, domain_service, usage_detection_service
from .schemas import TermCreate, TermUpdate, RelationCreate, DefinitionCreate, ScanBody, ConfidenceThreshold, OntologyInspect, OntologyImport, TranslationRequest
from starlette.concurrency import run_in_threadpool  # slow sync work off the event loop


router = APIRouter(prefix="/api/v1/glossary", tags=["glossary-api"], dependencies=[Depends(require_api_user)])

# Default tenant during migration
DEFAULT_TENANT = "default"


def _get_db():
    """Get database session — uses packages.core.StorageProvider when available."""
    try:
        from packages.core.database.provider import get_storage
        storage = get_storage()          # the shared provider: one engine for the whole process
        with storage.get_session() as db:
            yield db
    except ImportError:
        from core.database import SessionLocal
        db = SessionLocal()
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()



# ── Write rules (aligned with the HTML glossary routes, ISO 25010 audit 28 Nov 2026) ──
# The global guard already limits glossary writes to admin / analyst / semantic engineer.
# Lifecycle actions follow the HTML pages: validate and archive by an admin or the term owner,
# restore by an admin, delete by an admin, the owner or the creator. Ontology import reads a
# URL or a server file: admin only.

def _is_admin(user) -> bool:
    return getattr(user, "role", None) == "admin"


def _owner_or_admin(user, term) -> bool:
    return _is_admin(user) or term.owner_id == user.id


def _forbidden(message: str):
    raise HTTPException(403, detail=message)


def _check_ontology_source(source: str) -> str:
    """Accept an http(s) URL, or a file under the application's data/ folder; nothing else."""
    import os
    from urllib.parse import urlparse
    src = (source or "").strip()
    scheme = urlparse(src).scheme.lower()
    if scheme in ("http", "https"):
        return src
    if scheme and len(scheme) > 1:          # file:, ftp:, gopher:, data: ... (one letter = Windows drive)
        raise HTTPException(400, detail="Only http(s) URLs or files under the data/ folder are accepted")
    root = os.path.realpath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "data"))
    path = os.path.realpath(src if os.path.isabs(src) else os.path.join(root, src))
    if os.path.commonpath([root, path]) != root or not os.path.isfile(path):
        raise HTTPException(400, detail="Only http(s) URLs or files under the data/ folder are accepted")
    return path

def _error(code: str, message: str, status: int = 400, details: dict = None):
    return JSONResponse(
        {"error": {"code": code, "message": message, "details": details or {}}},
        status_code=status,
    )


def _envelope(data: list, total: int, page: int, per_page: int, base_url: str):
    total_pages = max(1, math.ceil(total / per_page))
    return {
        "data": data,
        "meta": {
            "total": total,
            "page": page,
            "per_page": per_page,
            "total_pages": total_pages,
        },
        "links": {
            "self": f"{base_url}?page={page}&per_page={per_page}",
            "first": f"{base_url}?page=1&per_page={per_page}",
            "last": f"{base_url}?page={total_pages}&per_page={per_page}",
            "next": f"{base_url}?page={page + 1}&per_page={per_page}" if page < total_pages else None,
            "prev": f"{base_url}?page={page - 1}&per_page={per_page}" if page > 1 else None,
        },
    }


def _term_to_dict(term: GlossaryTerm, lang: str = "en") -> dict:
    definition = next((d for d in term.definitions if d.language == lang), None)
    if not definition and term.definitions:
        definition = term.definitions[0]

    return {
        "id": term.id,
        "tenant_id": term.tenant_id,
        "term": term.term,
        "term_type": term.term_type,
        "abbreviation": term.abbreviation,
        "domain": term.domain,
        "status": term.status,
        "owner_id": term.owner_id,
        "tags": safe_json_field(term.tags, default=[], expect_type=list),
        "definition": {
            "language": definition.language,
            "text": definition.definition,
            "example": definition.example,
            "source": definition.source,
        } if definition else None,
        "created_at": term.created_at.isoformat() if term.created_at else None,
        "updated_at": term.updated_at.isoformat() if term.updated_at else None,
    }


# ── LIST & SEARCH ──

@router.get("/terms")
async def list_terms(
    db: Session = Depends(_get_db),
    q: str = "",
    status: str = "",
    domain: str = "",
    lang: str = "en",
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=200),
    sort: str = "term",
    order: str = "asc",
):
    """List glossary terms with pagination, filtering, and search."""
    tenant_id = DEFAULT_TENANT

    query = db.query(GlossaryTerm).filter(
        GlossaryTerm.tenant_id == tenant_id,
        GlossaryTerm.principal_term_id == None,
    )

    if q:
        pattern = f"%{q}%"
        from sqlalchemy import or_
        query = query.outerjoin(GlossaryDefinition).filter(
            or_(
                GlossaryTerm.term.ilike(pattern),
                GlossaryTerm.abbreviation.ilike(pattern),
                GlossaryDefinition.definition.ilike(pattern),
            )
        ).distinct()

    if status and status in GLOSSARY_STATUSES:
        query = query.filter(GlossaryTerm.status == status)

    if domain:
        query = query.filter(GlossaryTerm.domain == domain)

    # Sort
    sort_col = getattr(GlossaryTerm, sort, GlossaryTerm.term)
    if order == "desc":
        sort_col = sort_col.desc()
    query = query.order_by(sort_col)

    total = query.count()
    terms = query.offset((page - 1) * per_page).limit(per_page).all()

    return _envelope(
        data=[_term_to_dict(t, lang) for t in terms],
        total=total,
        page=page,
        per_page=per_page,
        base_url="/api/v1/glossary/terms",
    )


@router.get("/terms/search")
async def search_terms(
    db: Session = Depends(_get_db),
    q: str = "",
    limit: int = Query(20, ge=1, le=100),
):
    """Quick search for autocomplete."""
    results = term_service.search_terms(db, DEFAULT_TENANT, q, limit)
    return {"data": results}


# ── TERM DETAIL ──

@router.get("/terms/{term_id}")
async def get_term(
    term_id: int,
    lang: str = "en",
    db: Session = Depends(_get_db),
):
    """Get full term detail."""
    term = term_service.get_term(db, term_id, tenant_id=DEFAULT_TENANT)
    if not term:
        return _error("TERM_NOT_FOUND", f"Term {term_id} not found", 404)

    if term.principal_term_id:
        return _error("TERM_IS_ALIAS", "This term is an alias", 400,
                       {"principal_term_id": term.principal_term_id})

    detail = term_service.get_term_detail(db, term, lang)

    result = _term_to_dict(term, lang)
    result["definitions"] = {
        d.language: {
            "text": d.definition,
            "example": d.example,
            "source": d.source,
        }
        for d in term.definitions
    }
    result["aliases"] = [{"id": a.id, "term": a.term} for a in detail["aliases"]]
    result["relations"] = [
        {
            "id": r.id,
            "type": r.relation_type,
            "direction": r.direction,
            "term_id": r.target_term_id if r.direction == "outgoing" else r.source_term_id,
            "term_name": (r.target_term.term if r.direction == "outgoing" else r.source_term.term),
        }
        for r in detail["relations"]
    ]
    result["comment_count"] = detail["comment_count"]
    result["history_count"] = detail["history_count"]

    return {"data": result}


# ── GRAPH ──

@router.get("/graph")
async def graph_data(
    center_id: Optional[int] = None,
    depth: int = Query(2, ge=1, le=5),
    db: Session = Depends(_get_db),
):
    """Get relationship graph data for D3.js visualization."""
    data = relation_service.get_graph_data(db, DEFAULT_TENANT, center_id, depth)
    return {"data": data}


# ── METADATA ──

@router.get("/meta/domains")
async def list_domains(db: Session = Depends(_get_db)):
    """Get all unique domains."""
    domains = term_service.get_all_domains(db, DEFAULT_TENANT)
    return {"data": domains}


@router.get("/meta/tags")
async def list_tags(db: Session = Depends(_get_db)):
    """Get all unique tags."""
    tags = term_service.get_all_tags(db, DEFAULT_TENANT)
    return {"data": tags}


@router.get("/meta/status-counts")
async def status_counts(db: Session = Depends(_get_db)):
    """Get term count per status."""
    counts = term_service.get_status_counts(db, DEFAULT_TENANT)
    return {"data": counts}


# ── CREATE ──

@router.post("/terms", status_code=201)
async def create_term(
    body: TermCreate,
    db: Session = Depends(_get_db),
    current_user=Depends(require_api_user),
):
    """Create a new glossary term."""
    # Check for duplicates
    existing = term_service.detect_synonyms(db, DEFAULT_TENANT, body.term)
    if existing:
        return _error(
            "TERM_EXISTS",
            f"A term with this name already exists (id={existing[0].id})",
            409,
            {"existing_id": existing[0].id, "existing_term": existing[0].term},
        )

    term = term_service.create_term(
        db,
        tenant_id=DEFAULT_TENANT,
        term=body.term,
        term_type=body.term_type,
        abbreviation=body.abbreviation,
        domain=body.domain,
        owner_id=body.owner_id,
        tags=body.tags,
        created_by=current_user.id,
    )

    return {"data": _term_to_dict(term)}


# ── UPDATE ──

@router.patch("/terms/{term_id}")
async def update_term(
    term_id: int,
    body: TermUpdate,
    lang: str = "en",
    db: Session = Depends(_get_db),
    current_user=Depends(require_api_user),
):
    """Update a glossary term's fields and/or definition."""
    term = term_service.get_term(db, term_id, tenant_id=DEFAULT_TENANT)
    if not term:
        return _error("TERM_NOT_FOUND", f"Term {term_id} not found", 404)

    changes = term_service.update_term(
        db,
        term,
        user_id=current_user.id,
        updates=body.model_dump(exclude_none=True),
        lang=lang,
    )

    return {
        "data": _term_to_dict(term, lang),
        "changes": [{"field": c[0], "old": c[1], "new": c[2]} for c in changes],
    }


# ── DELETE ──

@router.delete("/terms/{term_id}", status_code=200)
async def delete_term(
    term_id: int,
    db: Session = Depends(_get_db),
    current_user=Depends(require_api_user),
):
    """Delete a glossary term and all associated data."""
    term = term_service.get_term(db, term_id, tenant_id=DEFAULT_TENANT)
    if not term:
        return _error("TERM_NOT_FOUND", f"Term {term_id} not found", 404)

    if not (_is_admin(current_user) or current_user.id in (term.owner_id, term.created_by)):
        _forbidden("Only an admin, the owner or the creator can delete this term")
    term_name = term.term
    term_service.delete_term(db, term)

    return {"data": {"id": term_id, "term": term_name, "deleted": True}}


# ── RELATIONS ──

@router.post("/terms/{term_id}/relations", status_code=201)
async def add_relation(
    term_id: int,
    body: RelationCreate,
    db: Session = Depends(_get_db),
    current_user=Depends(require_api_user),
):
    """Add a relation from this term to another."""
    term = term_service.get_term(db, term_id, tenant_id=DEFAULT_TENANT)
    if not term:
        return _error("TERM_NOT_FOUND", f"Term {term_id} not found", 404)

    target = term_service.get_term(db, body.target_term_id, tenant_id=DEFAULT_TENANT)
    if not target:
        return _error("TERM_NOT_FOUND", f"Target term {body.target_term_id} not found", 404)

    try:
        relation = relation_service.add_relation(
            db,
            source=term,
            target=target,
            relation_type=body.relation_type,
            description=body.description,
            created_by=current_user.id,
        )
        return {"data": {
            "id": relation.id,
            "source_term_id": relation.source_term_id,
            "target_term_id": relation.target_term_id,
            "relation_type": relation.relation_type,
        }}
    except ValueError:
        return _error("RELATION_EXISTS", "A relation of this type already exists between these terms", 409)


# ── WIKIPEDIA LOOKUP ──

@router.get("/wikipedia-search")
async def wikipedia_search(
    term: str = Query(..., min_length=1),
    lang: str = "en",
    limit: int = Query(5, ge=1, le=10),
    scope_context: str = "",
):
    """Search Wikipedia for definitions of any term (no term_id required).

    Useful for the create form where no term exists yet.
    If scope_context is provided (e.g. "telecommunications"), it's appended
    to the search term to get domain-specific results.
    """
    search_term = f"{term} {scope_context}".strip() if scope_context else term
    definitions = wikipedia_service.search_definitions(search_term, lang=lang, limit=limit)
    return {
        "data": definitions,
        "meta": {
            "term": term,
            "lang": lang,
            "scope_context": scope_context,
            "result_count": len(definitions),
        },
    }


@router.get("/terms/{term_id}/wikipedia-lookup")
async def wikipedia_lookup(
    term_id: int,
    lang: str = "en",
    limit: int = Query(5, ge=1, le=10),
    q: str = Query("", description="Override search query. Defaults to the term name."),
    db: Session = Depends(_get_db),
):
    """Search Wikipedia for definitions of this term.

    Returns candidate definitions from Wikipedia in the requested language.
    The optional `q` parameter lets the user override the search query
    (e.g. to search in a different language or with a different phrasing).
    """
    term = term_service.get_term(db, term_id, tenant_id=DEFAULT_TENANT)
    if not term:
        return _error("TERM_NOT_FOUND", f"Term {term_id} not found", 404)

    # Use user-supplied query if provided, otherwise fall back to term name.
    # Never append the domain — it produces irrelevant Wikipedia results.
    search_term = q.strip() if q.strip() else term.term
    definitions = wikipedia_service.search_definitions(search_term, lang=lang, limit=limit)

    return {
        "data": definitions,
        "meta": {
            "term": term.term,
            "search_query": search_term,
            "lang": lang,
            "result_count": len(definitions),
        },
    }


# ── GLOSSARY DOMAINS ──

@router.get("/domains")
async def list_domains_with_counts(db: Session = Depends(_get_db)):
    """List all distinct glossary domains with term counts."""
    domains = domain_service.list_all_domains(db, DEFAULT_TENANT)
    return {"data": domains}


# ── PROJECT DOMAIN ACTIVATION ──

@router.get("/projects/{project_id}/domains")
async def get_project_domains(project_id: int, db: Session = Depends(_get_db)):
    """Get domains activated for a project."""
    domains = domain_service.get_project_domains(db, project_id)
    return {"data": domains}


@router.post("/projects/{project_id}/domains/{domain:path}/activate", status_code=200)
async def activate_project_domain(
    project_id: int, domain: str, db: Session = Depends(_get_db)
):
    """Activate a domain for a project."""
    activated = domain_service.activate_domain(db, project_id, domain)
    return {"data": {"activated": activated, "domain": domain}}


@router.post("/projects/{project_id}/domains/{domain:path}/deactivate", status_code=200)
async def deactivate_project_domain(
    project_id: int, domain: str, db: Session = Depends(_get_db)
):
    """Deactivate a domain for a project (DOM cannot be deactivated)."""
    if domain == domain_service.SYSTEM_DOMAIN:
        return _error("DOMAIN_SYSTEM", "Cannot deactivate the DOM domain", 403)
    deactivated = domain_service.deactivate_domain(db, project_id, domain)
    return {"data": {"deactivated": deactivated}}         # False: it was not active any more


# ── CROSS-DOMAIN SEARCH ──

@router.get("/cross-domain-search")
async def cross_domain_search(
    term: str = Query(..., min_length=1),
    lang: str = "en",
    exclude_domains: str = "",
    limit: int = Query(10, ge=1, le=50),
    db: Session = Depends(_get_db),
):
    """Search for a term across other domains (for import suggestions)."""
    excludes = [d.strip() for d in exclude_domains.split(",") if d.strip()] if exclude_domains else []

    results = domain_service.cross_domain_search(
        db,
        tenant_id=DEFAULT_TENANT,
        term_text=term,
        exclude_domains=excludes,
        lang=lang,
        limit=limit,
    )
    return {"data": results, "meta": {"term": term, "result_count": len(results)}}


# ── USAGE DETECTION (Semantic Usage Graph) ──

@router.post("/projects/{project_id}/scan-definitions")
async def scan_definitions(
    project_id: int,
    body: ScanBody = None,
    db: Session = Depends(_get_db),
    current_user=Depends(require_api_user),
):
    """
    Scan glossary definitions within a project's collection for term cross-references.
    
    Body (optional):
        languages: list of language codes (default: ["en", "fr", "nl", "de", "it", "pt", "es"])
        dry_run: bool (default: true) — if true, returns candidates without persisting
    
    Returns candidates and stats.
    """
    _b = body or ScanBody()
    languages = _b.languages
    dry_run = True  # scan-definitions always dry_run (apply separately)

    # Get project domains (collection boundary)
    domains = domain_service.get_project_domains(db, project_id)
    if not domains:
        return _error("NO_DOMAINS", "No glossary domains activated for this project", 400)

    candidates = (await run_in_threadpool(lambda: usage_detection_service.scan_definitions_for_usage(
        db,
        tenant_id=DEFAULT_TENANT,
        domains=domains,
        languages=languages,
    )))

    result = {
        "stats": {
            "domains_scanned": domains,
            "candidates_found": len(candidates),
        },
        "candidates": candidates,
    }

    if not dry_run:
        threshold = usage_detection_service.get_confidence_threshold(db, project_id)
        apply_result = usage_detection_service.apply_usage_relations(
            db, candidates,
            confidence_threshold=threshold,
            created_by=current_user.id,
        )
        db.commit()
        result["applied"] = apply_result

    return {"data": result}


@router.post("/projects/{project_id}/scan-documents")
async def scan_documents(
    project_id: int,
    body: ScanBody = None,
    db: Session = Depends(_get_db),
):
    """
    Scan project document passages for glossary term mentions.
    
    Body (optional):
        document_ids: list of document IDs to scan (null = all)
        dry_run: bool (default: true)
    
    Returns candidates and stats.
    """
    document_ids = None  # scan all documents
    dry_run = (body or ScanBody()).dry_run

    domains = domain_service.get_project_domains(db, project_id)
    if not domains:
        return _error("NO_DOMAINS", "No glossary domains activated for this project", 400)

    candidates = (await run_in_threadpool(lambda: usage_detection_service.scan_documents_for_terms(
        db,
        project_id=project_id,
        tenant_id=DEFAULT_TENANT,
        domains=domains,
        document_ids=document_ids,
    )))

    result = {
        "stats": {
            "domains_scanned": domains,
            "candidates_found": len(candidates),
        },
        "candidates": candidates,
    }

    if not dry_run:
        threshold = usage_detection_service.get_confidence_threshold(db, project_id)
        apply_result = usage_detection_service.apply_term_mentions(
            db, candidates,
            confidence_threshold=threshold,
        )
        db.commit()
        result["applied"] = apply_result

    return {"data": result}


@router.delete("/projects/{project_id}/auto-relations")
async def clear_auto_relations(
    project_id: int,
    source_type: str = None,
    db: Session = Depends(_get_db),
):
    """
    Remove auto-detected relations for this project's glossary collection.
    Optional query param source_type: "auto_definition" or "auto_document".
    """
    domains = domain_service.get_project_domains(db, project_id)
    if not domains:
        return _error("NO_DOMAINS", "No glossary domains activated for this project", 400)

    removed = usage_detection_service.clear_auto_relations(
        db,
        tenant_id=DEFAULT_TENANT,
        domains=domains,
        source_type=source_type,
    )
    db.commit()
    return {"data": {"removed": removed}}


@router.get("/projects/{project_id}/scan-stats")
async def scan_stats(
    project_id: int,
    db: Session = Depends(_get_db),
):
    """Get statistics about auto-detected vs manual relations in project scope."""
    domains = domain_service.get_project_domains(db, project_id)
    if not domains:
        return {"data": {"total_relations": 0, "manual": 0, "auto_definition": 0, "auto_document": 0, "needs_rescan": 0}}

    stats = usage_detection_service.get_scan_stats(
        db,
        tenant_id=DEFAULT_TENANT,
        domains=domains,
    )
    stats["confidence_threshold"] = usage_detection_service.get_confidence_threshold(db, project_id)
    return {"data": stats}


@router.put("/projects/{project_id}/confidence-threshold")
async def update_confidence_threshold(
    project_id: int,
    body: ConfidenceThreshold,
    db: Session = Depends(_get_db),
):
    """Update the usage detection confidence threshold for a project."""
    new_val = usage_detection_service.set_confidence_threshold(
        db, project_id, body.threshold, user_id=None,
    )
    db.commit()
    return {"data": {"threshold": new_val}}


# ── PROJECT-SCOPED GRAPH ──

@router.get("/projects/{project_id}/graph")
async def project_graph(
    project_id: int,
    center_term_id: Optional[int] = None,
    depth: int = Query(2, ge=1, le=3),
    include_documents: bool = True,
    include_auto: bool = True,
    categories: str = "",
    db: Session = Depends(_get_db),
):
    """
    Get project-scoped graph data for enhanced D3.js visualization.
    
    Scopes to project's activated glossary domains and documents.
    Returns nodes (terms + documents), categorized links, and stats.
    
    Query params:
        categories: comma-separated list (hierarchical,equivalence,associative,usage,evidence)
    """
    cat_list = [c.strip() for c in categories.split(",") if c.strip()] if categories else None

    data = relation_service.get_project_graph_data(
        db,
        tenant_id=DEFAULT_TENANT,
        project_id=project_id,
        center_term_id=center_term_id,
        depth=depth,
        include_documents=include_documents,
        include_auto=include_auto,
        categories=cat_list,
    )
    return {"data": data}


# ── Lexicon (backward-compatible highlighting API) ────────

@router.get("/lexicon")
def get_lexicon(db: Session = Depends(_get_db)):
    """Return glossary terms in lexicon format for client-side highlighting."""
    from packages.glossary.services import lexicon_service
    terms = lexicon_service.get_lexicon(db, tenant_id="default")
    return {"data": terms}


# ── Ontology Import ──────────────────────────────────────

@router.post("/ontology/inspect")
def inspect_ontology(
    body: OntologyInspect,
    db: Session = Depends(_get_db),
    current_user=Depends(require_api_user),
):
    """
    Inspect an OWL/RDF/SKOS ontology before importing.
    Returns stats, preview of classes, and detected languages.
    """
    from ..services import ontology_import_service

    source = (body.source or "").strip()
    if not source:
        raise HTTPException(400, detail="source is required (URL or file path)")
    if not _is_admin(current_user):
        _forbidden("Ontology import is reserved to STRADA admins")
    source = _check_ontology_source(source)

    fmt = body.fmt
    lang = body.lang

    try:
        result = ontology_import_service.inspect_ontology(
            source, format=fmt, lang=lang,
        )
        return {"data": result}
    except ImportError as e:
        raise HTTPException(501, detail=str(e))
    except Exception as e:
        raise HTTPException(400, detail=f"Failed to parse ontology: {str(e)}")


@router.post("/ontology/import")
def import_ontology(
    body: OntologyImport,
    db: Session = Depends(_get_db),
    current_user=Depends(require_api_user),
):
    """
    Import an OWL/RDF/SKOS ontology as glossary terms.
    
    Body: {
        "source": "https://…/obi.owl",
        "domain": "OBI",
        "format": "xml" (optional),
        "lang": "en" (optional),
        "include_definitions": true (optional),
        "include_relations": true (optional),
        "status": "draft" (optional),
        "term_type": "concept" (optional),
        "skip_deprecated": true (optional),
        "duplicate_strategy": "skip" (optional: skip|update|error),
        "uri_filter": "obolibrary.org/obo/OBI_" (optional)
    }
    
    Returns import stats: imported, skipped, updated, relations_created.
    """
    from ..services import ontology_import_service

    source = (body.source or "").strip()
    domain = (body.domain or "").strip()
    if not source:
        raise HTTPException(400, detail="source is required (URL or file path)")
    if not _is_admin(current_user):
        _forbidden("Ontology import is reserved to STRADA admins")
    source = _check_ontology_source(source)
    if not domain:
        raise HTTPException(400, detail="domain is required (e.g., 'OBI', 'DCAT')")

    # Resolve user ID (simplified — use 1 as default during migration)
    try:
        result = ontology_import_service.import_ontology(
            db,
            source=source,
            domain=domain,
            tenant_id=DEFAULT_TENANT,
            created_by=current_user.id,
            format=body.fmt,
            lang=body.lang,
            include_definitions=body.include_definitions,
            include_relations=body.include_relations,
            status=body.status,
            term_type=body.term_type,
            skip_deprecated=body.skip_deprecated,
            duplicate_strategy=body.duplicate_strategy,
            uri_filter=body.uri_filter,
        )
        return {"data": result}
    except ImportError as e:
        raise HTTPException(501, detail=str(e))
    except Exception as e:
        db.rollback()
        raise HTTPException(400, detail=f"Import failed: {str(e)}")


# ── Workflow endpoints ────────────────────────────────────────────────────────

@router.post("/terms/{term_id}/submit")
def submit_term(
    term_id: int,
    db: Session = Depends(_get_db),
    current_user=Depends(require_api_user),
):
    """Submit a draft term for validation."""
    from ..services import workflow_service
    term = db.query(GlossaryTerm).filter(GlossaryTerm.id == term_id).first()
    if not term:
        raise HTTPException(404, detail="Term not found")
    from core.models import User
    old = term.status
    admin_ids = [u.id for u in db.query(User.id).filter(User.role == "admin").all()]
    try:
        workflow_service.submit_for_validation(
            db, term, current_user.id,
            getattr(current_user, "display_name", None) or current_user.username, admin_ids)
    except ValueError as e:
        raise HTTPException(400, detail=str(e))
    db.commit()
    return {"data": {"id": term_id, "status": term.status, "previous_status": old}}


@router.post("/terms/{term_id}/validate")
def validate_term_endpoint(
    term_id: int,
    db: Session = Depends(_get_db),
    current_user=Depends(require_api_user),
):
    """Validate a term (move from pending_validation to validated)."""
    from ..services import workflow_service
    term = db.query(GlossaryTerm).filter(GlossaryTerm.id == term_id).first()
    if not term:
        raise HTTPException(404, detail="Term not found")
    if not _owner_or_admin(current_user, term):
        _forbidden("Only an admin or the term owner can validate")
    old = workflow_service.validate_term(
        db, term, current_user.id, getattr(current_user, "display_name", None) or current_user.username)
    db.commit()
    return {"data": {"id": term_id, "status": term.status, "previous_status": old}}


@router.post("/terms/{term_id}/archive")
def archive_term_endpoint(
    term_id: int,
    db: Session = Depends(_get_db),
    current_user=Depends(require_api_user),
):
    """Archive a term."""
    from ..services import workflow_service
    term = db.query(GlossaryTerm).filter(GlossaryTerm.id == term_id).first()
    if not term:
        raise HTTPException(404, detail="Term not found")
    if not _owner_or_admin(current_user, term):
        _forbidden("Only an admin or the term owner can archive")
    old = workflow_service.archive_term(db, term)
    db.commit()
    return {"data": {"id": term_id, "status": term.status, "previous_status": old}}


@router.post("/terms/{term_id}/restore")
def restore_term_endpoint(
    term_id: int,
    db: Session = Depends(_get_db),
    current_user=Depends(require_api_user),
):
    """Restore an archived term to draft."""
    from ..services import workflow_service
    term = db.query(GlossaryTerm).filter(GlossaryTerm.id == term_id).first()
    if not term:
        raise HTTPException(404, detail="Term not found")
    if not _is_admin(current_user):
        _forbidden("Only an admin can restore a term")
    old = workflow_service.restore_status(db, term)
    db.commit()
    return {"data": {"id": term_id, "status": term.status, "previous_status": old}}


@router.get("/terms/{term_id}/relations")
def get_term_relations(
    term_id: int,
    db: Session = Depends(_get_db),
):
    """Get all relations for a term (outgoing + incoming)."""
    term = db.query(GlossaryTerm).filter(GlossaryTerm.id == term_id).first()
    if not term:
        raise HTTPException(404, detail="Term not found")
    
    
    outgoing = db.query(GRel).filter(GRel.source_term_id == term_id).limit(200).all()
    incoming = db.query(GRel).filter(GRel.target_term_id == term_id).limit(200).all()
    
    def _rel(r, is_incoming=False):
        if is_incoming:
            other = db.query(GTerm).filter(GTerm.id == r.source_term_id).first()
            return {
                "id": r.id,
                "relation_type": r.relation_type,
                "source_term_id": r.source_term_id,
                "target_term_id": r.target_term_id,
                "target_term_label": other.term if other else None,
                "direction": "incoming",
                "source_type": getattr(r, "source", "manual"),
                "confidence": getattr(r, "confidence", None),
            }
        else:
            other = db.query(GTerm).filter(GTerm.id == r.target_term_id).first()
            return {
                "id": r.id,
                "relation_type": r.relation_type,
                "source_term_id": r.source_term_id,
                "target_term_id": r.target_term_id,
                "target_term_label": other.term if other else None,
                "direction": "outgoing",
                "source_type": getattr(r, "source", "manual"),
                "confidence": getattr(r, "confidence", None),
            }
    
    rels = [_rel(r) for r in outgoing] + [_rel(r, True) for r in incoming]
    return {"data": rels, "meta": {"total": len(rels)}}


@router.delete("/relations/{relation_id}")
def delete_relation(
    relation_id: int,
    db: Session = Depends(_get_db),
    current_user=Depends(require_api_user),
):
    """Delete a specific relation by ID."""
    from core.models import GlossaryRelation as GRel
    rel = db.query(GRel).filter(GRel.id == relation_id).first()
    if not rel:
        raise HTTPException(404, detail="Relation not found")
    db.delete(rel)
    db.commit()
    return {"data": {"id": relation_id, "deleted": True}}


@router.post("/terms/{term_id}/definitions")
def add_definition(
    term_id: int,
    body: DefinitionCreate,
    db: Session = Depends(_get_db),
    current_user=Depends(require_api_user),
):
    """Add a definition to a term."""
    from core.models import GlossaryDefinition
    term = db.query(GlossaryTerm).filter(GlossaryTerm.id == term_id).first()
    if not term:
        raise HTTPException(404, detail="Term not found")
    
    defn = GlossaryDefinition(
        term_id=term_id,
        language=body.language,
        definition=body.text,
        example=body.example,
    )
    db.add(defn)
    db.commit()
    db.refresh(defn)
    return {"data": {"id": defn.id, "language": body.language, "definition": body.text}}


# ── Auto-translation endpoints ─────────────────────────────────────────────

@router.get("/projects/{project_id}/translations/coverage")
def get_translation_coverage(
    project_id: int,
    db: Session = Depends(_get_db),
):
    """Translation coverage per language for the project's glossary collection."""
    from ..services.translation_service import get_translation_coverage
    return {"data": get_translation_coverage(db, project_id=project_id)}


@router.post("/projects/{project_id}/translations/translate")
def translate_collection(
    request: Request,
    project_id: int,
    body: TranslationRequest,
    db: Session = Depends(_get_db),
):
    """
    Auto-translate the project's glossary collection into one or more languages.

    Body:
        { "target_langs": ["fr", "de"], "dry_run": false }

    Only translates terms that have a non-empty EN source definition and
    do NOT already have a definition in the target language.
    """
    from ..services.translation_service import translate_collection
    from packages.core.config.languages import SUPPORTED_LANGUAGES
    from packages.documents.services.triage_service import get_api_key

    target_langs = body.target_languages
    dry_run = body.overwrite is False  # overwrite=False means dry_run preview

    # Validate languages
    invalid = [lang for lang in target_langs if lang not in SUPPORTED_LANGUAGES]
    if invalid:
        raise HTTPException(400, detail=f"Unsupported language(s): {invalid}. Supported: {SUPPORTED_LANGUAGES}")
    if not target_langs:
        raise HTTPException(400, detail="target_langs is required")

    api_key = get_api_key(db)
    from core.pipeline._anthropic import unavailable_reason
    reason = None if dry_run else unavailable_reason(db, api_key)     # a local engine needs no key
    if reason:
        raise HTTPException(400, detail=reason)

    # Resolve authenticated user for audit trail
    from core.auth import get_current_user as _get_user
    _user = _get_user(request, db)
    _user_id = _user.id if _user else 1

    result = translate_collection(
        db,
        project_id=project_id,
        target_langs=target_langs,
        api_key=api_key,
        updated_by=_user_id,
        dry_run=dry_run,
    )
    return {"data": result}


# ══════════════════════════════════════════════════════════════════════════════
# R-SEM-4 — Glossary Quality Dashboard
# ══════════════════════════════════════════════════════════════════════════════

@router.get("/{project_id}/glossary/quality")
def glossary_quality(
    project_id: int,
    db: Session = Depends(_get_db),
    current_user=Depends(require_api_user),
):
    """
    R-SEM-4: Return a quality snapshot for the project's active glossary.

    Metrics returned:
      total_terms          — all terms in active domains
      validated            — status == validated
      draft                — status == draft (pending review)
      with_definition      — have at least one definition entry
      with_skos_relation   — have at least one SKOS broader/narrower/related
      with_dc_mapping      — have at least one accepted SKOS InterMapping
      with_abbreviation    — have a non-empty abbreviation
      coverage_pct         — validated / total * 100
      definition_pct       — with_definition / total * 100
      skos_pct             — with_skos_relation / validated * 100
      dc_mapping_pct       — with_dc_mapping / validated * 100
      avg_days_since_review — average days since status last changed
      stale_count          — validated terms not reviewed in > 90 days
      top_domains          — [{"domain": str, "validated": int, "draft": int}]
    """
    from datetime import timedelta
    from core.models import (
        GlossaryTerm, ProjectGlossaryDomain, GlossaryDefinition, SKOSInterMapping,
    )
    from core.models.glossary import GlossaryRelation

    from core.auth import get_project_role
    if get_project_role(db, current_user, project_id) is None:
        raise HTTPException(403, detail="No access to this project")

    # Active domains for project
    domains = [
        r[0] for r in
        db.query(ProjectGlossaryDomain.domain)
        .filter(ProjectGlossaryDomain.project_id == project_id)
        .all()
    ]
    if not domains:
        return {"ok": True, "data": {"total_terms": 0, "domains": []}}

    # Fetch all terms in active domains
    terms = (
        db.query(GlossaryTerm)
        .filter(
            GlossaryTerm.domain.in_(domains),
            GlossaryTerm.principal_term_id == None,
        )
        .all()
    )
    total    = len(terms)
    if total == 0:
        return {"ok": True, "data": {"total_terms": 0, "domains": []}}

    term_ids      = [t.id for t in terms]
    validated_ids = {t.id for t in terms if t.status == "validated"}

    # Terms with definitions
    def_ids = {
        row[0] for row in
        db.query(GlossaryDefinition.term_id)
        .filter(GlossaryDefinition.term_id.in_(term_ids))
        .distinct()
        .all()
    }

    # Terms with SKOS relations
    skos_ids = {
        row[0] for row in
        db.query(GlossaryRelation.source_term_id)
        .filter(GlossaryRelation.source_term_id.in_(term_ids))
        .distinct()
        .all()
    }

    # Terms with accepted SKOS InterMappings
    from sqlalchemy import String, cast
    try:
        mapped_ids = {
            row[0] for row in
            db.query(GlossaryTerm.id)
            .join(SKOSInterMapping, SKOSInterMapping.source_id == cast(GlossaryTerm.id, String))
            .filter(
                SKOSInterMapping.project_id == project_id,
                SKOSInterMapping.source_type == "glossary_term",
                SKOSInterMapping.status.notin_(["rejected"]),
                GlossaryTerm.id.in_(term_ids),
            )
            .distinct()
            .all()
        }
    except Exception:
        mapped_ids = set()

    # Terms with abbreviation
    abbrev_ids = {t.id for t in terms if t.abbreviation}

    # Staleness (> 90 days since creation, still validated, no definition)
    stale_threshold = utcnow() - timedelta(days=90)
    stale_count = sum(
        1 for t in terms
        if t.status == "validated"
        and t.id not in def_ids
        and (t.created_at or utcnow()) < stale_threshold
    )

    # Top domains breakdown
    domain_map: dict[str, dict] = {}
    for t in terms:
        d = t.domain or "unknown"
        if d not in domain_map:
            domain_map[d] = {"domain": d, "validated": 0, "draft": 0, "total": 0}
        domain_map[d]["total"] += 1
        if t.status == "validated":
            domain_map[d]["validated"] += 1
        elif t.status == "draft":
            domain_map[d]["draft"] += 1
    top_domains = sorted(domain_map.values(), key=lambda x: -x["total"])[:10]

    n_validated  = len(validated_ids)
    n_def        = len(def_ids)
    n_skos       = len(skos_ids)
    n_mapped     = len(mapped_ids)
    n_abbrev     = len(abbrev_ids)

    return {
        "ok": True,
        "data": {
            "total_terms":       total,
            "validated":         n_validated,
            "draft":             sum(1 for t in terms if t.status == "draft"),
            "with_definition":   n_def,
            "with_skos_relation":n_skos,
            "with_dc_mapping":   n_mapped,
            "with_abbreviation": n_abbrev,
            "coverage_pct":      round(n_validated / total * 100, 1) if total else 0,
            "definition_pct":    round(n_def / total * 100, 1) if total else 0,
            "skos_pct":          round(n_skos / n_validated * 100, 1) if n_validated else 0,
            "dc_mapping_pct":    round(n_mapped / n_validated * 100, 1) if n_validated else 0,
            "stale_count":       stale_count,
            "top_domains":       top_domains,
        },
    }
