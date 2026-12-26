"""
Business Glossary Routes (v0.10)

Full-featured glossary management with:
- Term CRUD with multilingual definitions
- Synonym/alias management with automatic redirection
- Status workflow (draft → validated → archived)
- Domain/tag categorization
- Approval workflow with notifications
- Version history with restore capability
- Collaborative comments/suggestions
- Excel import with conflict detection
- Visual relationship graph
"""
from core.timeutil import utcnow

from datetime import datetime
import json
import os
from typing import List

from fastapi import APIRouter, Depends, Request, Form, UploadFile, File, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from sqlalchemy.orm import Session
from sqlalchemy import or_, func, case

from core.database import get_db
from core.ai_json import safe_json_field
from core.models import (
    User, GlossaryTerm, GlossaryDefinition, GlossaryRelation,
    GlossaryHistory, GlossaryComment, GlossaryNotification, GlossaryImportBatch,
    ProjectGlossaryDomain,
    GLOSSARY_STATUSES, GLOSSARY_LANGUAGES, RELATION_TYPES
)
from core.auth import get_current_user
from core.uploads import read_upload

# ── Role helpers ─────────────────────────────────────────────────────────────
# semantic_engineer has full write rights on all vocabulary artefacts
_GLOSSARY_WRITERS = ("admin", "analyst", "semantic_engineer")

router = APIRouter(prefix="/glossary", tags=["glossary"])


def get_templates(request: Request):
    """Get templates from app state to avoid circular import."""
    return request.app.state.templates


# ══════════════════════════════════════════════
# HELPER FUNCTIONS
# ══════════════════════════════════════════════

def get_term_context(db: Session, term: GlossaryTerm, lang: str = "en") -> dict:
    """Build a context dict for a glossary term with all related data."""
    definition = next((d for d in term.definitions if d.language == lang), None)
    if not definition and term.definitions:
        definition = term.definitions[0]
    
    # Get aliases (terms pointing to this as principal)
    aliases = db.query(GlossaryTerm).filter(
        GlossaryTerm.principal_term_id == term.id
    ).all()
    
    # Get relations
    outgoing = db.query(GlossaryRelation).filter(
        GlossaryRelation.source_term_id == term.id
    ).all()
    incoming = db.query(GlossaryRelation).filter(
        GlossaryRelation.target_term_id == term.id
    ).all()
    
    # Build combined relations list with direction indicator
    all_relations = []
    for r in outgoing:
        r.direction = "outgoing"
        all_relations.append(r)
    for r in incoming:
        r.direction = "incoming"
        all_relations.append(r)
    
    # Group relations by type
    relations_grouped = {}
    for r in all_relations:
        if r.relation_type not in relations_grouped:
            relations_grouped[r.relation_type] = []
        relations_grouped[r.relation_type].append(r)
    
    # Parse tags
    tags = safe_json_field(term.tags, default=[], expect_type=list)
    
    return {
        "term": term,
        "definition": definition,
        "aliases": aliases,
        "outgoing_relations": outgoing,
        "incoming_relations": incoming,
        "relations": all_relations,
        "relations_grouped": relations_grouped,
        "tags": tags,
        "comment_count": len(term.comments),
        "history_count": len(term.history),
    }


def create_history_entry(db: Session, term: GlossaryTerm, action: str, 
                         user_id: int, field: str = None, old_val: str = None, 
                         new_val: str = None, snapshot: bool = True):
    """Create a history entry for a term change."""
    entry = GlossaryHistory(
        term_id=term.id,
        action=action,
        changed_by=user_id,
        field_changed=field,
        old_value=old_val,
        new_value=new_val,
    )
    if snapshot:
        # Create snapshot of current state
        snap = {
            "term": term.term,
            "term_type": term.term_type,
            "abbreviation": term.abbreviation,
            "domain": term.domain,
            "status": term.status,
            "tags": term.tags,
            "definitions": [
                {"language": d.language, "definition": d.definition,
                 "example": d.example, "source": d.source}
                for d in term.definitions
            ]
        }
        entry.snapshot = json.dumps(snap)
    db.add(entry)
    return entry


def send_notification(db: Session, user_id: int, term_id: int, 
                      notif_type: str, title: str, message: str = None):
    """Send a notification to a user."""
    notif = GlossaryNotification(
        user_id=user_id,
        term_id=term_id,
        notification_type=notif_type,
        title=title,
        message=message
    )
    db.add(notif)


def detect_synonyms(db: Session, term_text: str, exclude_id: int = None) -> List[GlossaryTerm]:
    """Find potential synonyms based on term similarity."""
    # Simple approach: look for exact match or very similar terms
    term_lower = term_text.lower().strip()
    
    query = db.query(GlossaryTerm).filter(
        or_(
            func.lower(GlossaryTerm.term) == term_lower,
            func.lower(GlossaryTerm.abbreviation) == term_lower,
        )
    )
    if exclude_id:
        query = query.filter(GlossaryTerm.id != exclude_id)
    
    return query.all()


# ══════════════════════════════════════════════
# MAIN GLOSSARY VIEW
# ══════════════════════════════════════════════

@router.get("/", response_class=HTMLResponse)
def glossary_list(
    request: Request,
    q: str = "",
    status: str = "",
    domain: str = "",
    tag: str = "",
    lang: str = None,
    db: Session = Depends(get_db),
):
    """Main glossary view organized alphabetically."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse("/login", status_code=302)
    
    # Use user's default language if not specified
    if not lang:
        lang = getattr(user, 'default_language', 'en') or 'en'
    
    # domain="all" is an explicit "show everything" signal from the UI.
    # Without it, an empty domain="" would fall back to active_domains
    # (project-scoped filter) which can silently restrict to e.g. DOM only.
    force_all_domains = (domain == "all")
    if force_all_domains:
        domain = ""   # clear for downstream filter logic

    # Determine domain filtering from project context
    last_project_id = request.cookies.get("last_project_id")
    active_domains = None
    
    if last_project_id and not force_all_domains:
        try:
            pid = int(last_project_id)
            rows = db.query(ProjectGlossaryDomain.domain).filter(
                ProjectGlossaryDomain.project_id == pid
            ).all()
            active_domains = [r[0] for r in rows] if rows else None
        except (ValueError, TypeError):
            pass
    
    # All domains for filter display
    all_domain_rows = db.query(GlossaryTerm.domain, func.count(GlossaryTerm.id)).filter(
        GlossaryTerm.domain != None, GlossaryTerm.domain != "",
        GlossaryTerm.principal_term_id == None,
    ).group_by(GlossaryTerm.domain).order_by(GlossaryTerm.domain).all()
    all_domains_with_counts = [(d, c) for d, c in all_domain_rows if d]
    
    # ── Build base filter (reused for counts and AJAX) ──
    query = db.query(GlossaryTerm).filter(
        GlossaryTerm.principal_term_id == None
    )
    
    # Domain filtering
    if domain:
        query = query.filter(GlossaryTerm.domain == domain)
    elif active_domains:
        query = query.filter(GlossaryTerm.domain.in_(active_domains))
    
    # Search filter
    if q:
        search_pattern = f"%{q}%"
        query = query.outerjoin(GlossaryDefinition).filter(
            or_(
                GlossaryTerm.term.ilike(search_pattern),
                GlossaryTerm.abbreviation.ilike(search_pattern),
                GlossaryDefinition.definition.ilike(search_pattern),
            )
        ).distinct()
    
    # Status filter
    if status and status in GLOSSARY_STATUSES:
        query = query.filter(GlossaryTerm.status == status)
    
    # Tag filter
    if tag:
        query = query.filter(GlossaryTerm.tags.contains(f'"{tag}"'))
    
    # ── Lightweight: only get letter counts (no full term load) ──
    # Use func.upper + func.substr for letter grouping in SQL
    letter_expr = func.upper(func.substr(GlossaryTerm.term, 1, 1))
    letter_counts_raw = (
        query.with_entities(letter_expr.label("letter"), func.count(GlossaryTerm.id))
        .group_by(letter_expr)
        .all()
    )
    
    # Build letter→count map
    letter_counts = {}
    total = 0
    for letter, count in letter_counts_raw:
        if not letter or not letter.isalpha():
            letter = '#'
        if letter in letter_counts:
            letter_counts[letter] += count
        else:
            letter_counts[letter] = count
        total += count
    
    sorted_letters = sorted([l for l in letter_counts.keys() if l != '#'])
    if '#' in letter_counts:
        sorted_letters.append('#')
    letters_with_terms = set(letter_counts.keys())
    
    # ── For search results or small sets (<200), load inline ──
    terms_by_letter = {}
    inline_loaded = False
    if q or total <= 200:
        from sqlalchemy.orm import joinedload
        all_terms = query.options(
            joinedload(GlossaryTerm.definitions)
        ).order_by(GlossaryTerm.term).all()
        total = len(all_terms)
        
        for term in all_terms:
            first_char = term.term[0].upper() if term.term else '#'
            if not first_char.isalpha():
                first_char = '#'
            if first_char not in terms_by_letter:
                terms_by_letter[first_char] = []
            
            definition = next((d for d in term.definitions if d.language == lang), None)
            if not definition and term.definitions:
                definition = term.definitions[0]
            
            terms_by_letter[first_char].append({
                "term": term,
                "definition": definition,
            })
        
        # Re-sort
        sorted_letters = sorted([l for l in terms_by_letter.keys() if l != '#'])
        if '#' in terms_by_letter:
            sorted_letters.append('#')
        terms_by_letter = {l: terms_by_letter[l] for l in sorted_letters}
        inline_loaded = True
    
    # Get all domains for filter
    all_domains = db.query(GlossaryTerm.domain).filter(
        GlossaryTerm.domain != None,
        GlossaryTerm.domain != ""
    ).distinct().all()
    domains = sorted(set(d[0] for d in all_domains if d[0]))
    
    # All tags for filter
    all_tags = set()
    for t in db.query(GlossaryTerm.tags).filter(GlossaryTerm.tags != None).all():
        if t[0]:
            try:
                parsed = safe_json_field(t[0], default=[], expect_type=list)
                if isinstance(parsed, list):
                    all_tags.update(parsed)
            except (ValueError, TypeError):
                pass  # malformed tag JSON — skip silently
    tags_list = sorted(all_tags)
    
    # Status counts (single query with case)
    status_counts_q = db.query(
        func.sum(case((GlossaryTerm.status == "draft", 1), else_=0)),
        func.sum(case((GlossaryTerm.status == "validated", 1), else_=0)),
        func.sum(case((GlossaryTerm.status == "archived", 1), else_=0)),
    ).filter(GlossaryTerm.principal_term_id == None).first()
    status_counts = {
        "draft": status_counts_q[0] or 0,
        "validated": status_counts_q[1] or 0,
        "archived": status_counts_q[2] or 0,
    }
    
    # User notifications
    notifications = db.query(GlossaryNotification).filter(
        GlossaryNotification.user_id == user.id,
        GlossaryNotification.read == False
    ).order_by(GlossaryNotification.created_at.desc()).limit(10).all()
    
    # Get last project ID from session/cookie for "back to project" link
    last_project_id = request.cookies.get("last_project_id")
    
    return get_templates(request).TemplateResponse(request, "glossary/list.html", {"data_context": "dash",
        "current_user": user,
        "can_edit": getattr(user, "role", None) in _GLOSSARY_WRITERS,
        "terms_by_letter": terms_by_letter,
        "letter_counts": {l: letter_counts.get(l, 0) for l in sorted_letters},
        "letters_with_terms": letters_with_terms,
        "inline_loaded": inline_loaded,
        "total": total,
        "q": q,
        "status_filter": status,
        "domain_filter": domain,
        "force_all_domains": force_all_domains,
        "tag_filter": tag,
        "lang": lang,
        "domains": domains,
        "all_domains_with_counts": all_domains_with_counts,
        "active_domains": active_domains,
        "tags": tags_list,
        "status_counts": status_counts,
        "notifications": notifications,
        "languages": GLOSSARY_LANGUAGES,
        "last_project_id": last_project_id,
    })


# ══════════════════════════════════════════════
# TERM CRUD
# ══════════════════════════════════════════════

@router.get("/term/{term_id}", response_class=HTMLResponse)
def term_detail(request: Request, term_id: int, lang: str = None, db: Session = Depends(get_db)):
    """View a single glossary term with all details."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse("/login", status_code=302)
    
    # Use user's default language if not specified
    if not lang:
        lang = getattr(user, 'default_language', 'en') or 'en'
    
    term = db.get(GlossaryTerm, term_id)
    if not term:
        raise HTTPException(404, "Term not found")
    
    # If this is an alias, redirect to principal
    if term.principal_term_id:
        return RedirectResponse(f"/glossary/term/{term.principal_term_id}", status_code=302)
    
    ctx = get_term_context(db, term, lang)
    
    # Get all definitions for language tabs
    definitions_by_lang = {d.language: d for d in term.definitions}
    
    # Get related terms for the graph
    related_terms = set()
    for rel in ctx["outgoing_relations"]:
        related_terms.add(rel.target_term_id)
    for rel in ctx["incoming_relations"]:
        related_terms.add(rel.source_term_id)
    
    related_term_data = []
    for tid in related_terms:
        t = db.get(GlossaryTerm, tid)
        if t:
            related_term_data.append({"id": t.id, "term": t.term, "status": t.status})
    
    # Get last project ID for project-scoped features
    last_project_id = request.cookies.get("last_project_id")
    project_domains = []
    if last_project_id:
        try:
            pid = int(last_project_id)
            project_domains = [
                r.domain for r in db.query(ProjectGlossaryDomain).filter(
                    ProjectGlossaryDomain.project_id == pid
                ).all()
            ]
        except (ValueError, TypeError):
            pass

    return get_templates(request).TemplateResponse(request, "glossary/term_detail.html", {"data_context": "dash", 
        "current_user": user,
        **ctx,
        "definitions_by_lang": definitions_by_lang,
        "lang": lang,
        "languages": GLOSSARY_LANGUAGES,
        "relation_types": RELATION_TYPES,
        "related_terms": related_term_data,
        "can_edit": user.role in _GLOSSARY_WRITERS or term.owner_id == user.id,
        "can_validate": user.role in _GLOSSARY_WRITERS or term.owner_id == user.id,
        "last_project_id": last_project_id,
        "project_domains": project_domains,
        "aliases":        [],
        "comment_count":  0,
        "definition":     definitions_by_lang.get(lang),
        "relations":      (ctx.get("outgoing_relations", []) + ctx.get("incoming_relations", [])),
    })


@router.get("/new", response_class=HTMLResponse)
def new_term_form(request: Request, db: Session = Depends(get_db)):
    """Form to create a new glossary term."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse("/login", status_code=302)
    
    # Get domains for dropdown
    all_domains = db.query(GlossaryTerm.domain).filter(
        GlossaryTerm.domain != None,
        GlossaryTerm.domain != ""
    ).distinct().all()
    domains = sorted(set(d[0] for d in all_domains if d[0]))
    
    # Get all users for owner selection
    users = db.query(User).filter(User.active == True).order_by(User.display_name).all()
    
    # Determine project domain context
    last_project_id = request.cookies.get("last_project_id")
    project_domains = []
    if last_project_id:
        try:
            pid = int(last_project_id)
            project_domains = [
                r.domain for r in db.query(ProjectGlossaryDomain).filter(
                    ProjectGlossaryDomain.project_id == pid
                ).all()
            ]
        except (ValueError, TypeError):
            pass
    
    return get_templates(request).TemplateResponse(request, "glossary/term_form.html", {"data_context": "dash", 
        "current_user": user,
        "term": None,
        "definition": None,
        "domains": domains,
        "users": users,
        "languages": GLOSSARY_LANGUAGES,
        "mode": "create",
        "project_domains": project_domains,
        "lang":     "en",
        "tags_str": "",
    })


@router.get("/resolve-conflict", response_class=HTMLResponse)
def resolve_conflict(
    request: Request,
    term: str = "",
    existing_id: int = 0,
    db: Session = Depends(get_db),
):
    """Show conflict resolution page when a term already exists."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse("/login", status_code=302)
    
    existing = db.get(GlossaryTerm, existing_id) if existing_id else None
    if not existing:
        # No conflict found, redirect back to create
        return RedirectResponse("/glossary/new", status_code=302)
    
    # Get first definition for display
    lang = getattr(user, 'default_language', 'en') or 'en'
    existing_def = next((d for d in existing.definitions if d.language == lang), None)
    if not existing_def and existing.definitions:
        existing_def = existing.definitions[0]
    
    return get_templates(request).TemplateResponse(request, "glossary/resolve_conflict.html", {
        "current_user": user,
        "new_term": term,
        "existing": existing,
        "existing_def": existing_def,
        "lang": lang,
    })


@router.post("/new")
def create_term(
    request: Request,
    term: str = Form(...),
    term_type: str = Form("vocabulary"),
    abbreviation: str = Form(""),
    domain: str = Form(""),
    owner_id: str = Form(""),
    tags: str = Form(""),
    language: str = Form("en"),
    definition: str = Form(""),
    example: str = Form(""),
    source: str = Form(""),
    db: Session = Depends(get_db),
):
    """Create a new glossary term."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse("/login", status_code=302)
    
    # Parse owner_id
    parsed_owner_id = int(owner_id) if owner_id and owner_id.strip() else None
    
    # Check for existing term WITHIN THE SAME DOMAIN
    existing = db.query(GlossaryTerm).filter(
        func.lower(GlossaryTerm.term) == term.lower().strip(),
        GlossaryTerm.domain == (domain.strip() if domain else None),
    ).first()
    if existing:
        return RedirectResponse(
            f"/glossary/resolve-conflict?term={term}&existing_id={existing.id}",
            status_code=302
        )
    
    # Parse tags
    tags_list = [t.strip() for t in tags.split(",") if t.strip()] if tags else []
    
    # Create term
    new_term = GlossaryTerm(
        term=term.strip(),
        term_type=term_type,
        abbreviation=abbreviation.strip() if abbreviation else None,
        domain=domain.strip() if domain else None,
        owner_id=parsed_owner_id if parsed_owner_id else user.id,
        status="draft",
        tags=json.dumps(tags_list) if tags_list else None,
        created_by=user.id,
    )
    db.add(new_term)
    db.flush()
    
    # Create definition
    if definition.strip():
        new_def = GlossaryDefinition(
            term_id=new_term.id,
            language=language,
            definition=definition.strip(),
            example=example.strip() if example else None,
            source=source.strip() if source else None,
            updated_by=user.id,
        )
        db.add(new_def)
    
    # Create history entry
    create_history_entry(db, new_term, "created", user.id)
    
    db.commit()
    
    return RedirectResponse(f"/glossary/term/{new_term.id}", status_code=302)


@router.get("/term/{term_id}/edit", response_class=HTMLResponse)
def edit_term_form(request: Request, term_id: int, lang: str = "en", db: Session = Depends(get_db)):
    """Form to edit a glossary term."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse("/login", status_code=302)
    
    term = db.get(GlossaryTerm, term_id)
    if not term:
        raise HTTPException(404, "Term not found")
    
    # Check permissions
    if user.role not in _GLOSSARY_WRITERS and term.owner_id != user.id:
        raise HTTPException(403, "Permission denied")
    
    definition = next((d for d in term.definitions if d.language == lang), None)
    
    # Get domains
    all_domains = db.query(GlossaryTerm.domain).filter(
        GlossaryTerm.domain != None
    ).distinct().all()
    domains = sorted(set(d[0] for d in all_domains if d[0]))
    
    users = db.query(User).filter(User.active == True).order_by(User.display_name).all()
    
    return get_templates(request).TemplateResponse(request, "glossary/term_form.html", {"data_context": "dash", 
        "current_user": user,
        "term": term,
        "definition": definition,
        "domains": domains,
        "users": users,
        "languages": GLOSSARY_LANGUAGES,
        "lang": lang,
        "tags_str": ", ".join(safe_json_field(term.tags, default=[], expect_type=list)),
        "mode": "edit",
        "project_domains": [],
    })


@router.post("/term/{term_id}/edit")
def update_term(
    request: Request,
    term_id: int,
    term: str = Form(...),
    term_type: str = Form("vocabulary"),
    abbreviation: str = Form(""),
    domain: str = Form(""),
    owner_id: str = Form(""),
    tags: str = Form(""),
    language: str = Form("en"),
    definition: str = Form(""),
    example: str = Form(""),
    source: str = Form(""),
    db: Session = Depends(get_db),
):
    """Update an existing glossary term."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse("/login", status_code=302)
    
    # Parse owner_id
    parsed_owner_id = int(owner_id) if owner_id and owner_id.strip() else None
    
    existing = db.get(GlossaryTerm, term_id)
    if not existing:
        raise HTTPException(404, "Term not found")
    
    # Check permissions
    if user.role not in _GLOSSARY_WRITERS and existing.owner_id != user.id:
        raise HTTPException(403, "Permission denied")
    
    # Track changes
    changes = []
    
    if existing.term != term.strip():
        changes.append(("term", existing.term, term.strip()))
        existing.term = term.strip()
    
    if existing.term_type != term_type:
        changes.append(("term_type", existing.term_type, term_type))
        existing.term_type = term_type
    
    new_abbr = abbreviation.strip() if abbreviation else None
    if existing.abbreviation != new_abbr:
        changes.append(("abbreviation", existing.abbreviation, new_abbr))
        existing.abbreviation = new_abbr
    
    new_domain = domain.strip() if domain else None
    if existing.domain != new_domain:
        changes.append(("domain", existing.domain, new_domain))
        existing.domain = new_domain
    
    if parsed_owner_id and existing.owner_id != parsed_owner_id:
        changes.append(("owner_id", str(existing.owner_id), str(parsed_owner_id)))
        existing.owner_id = parsed_owner_id
    
    tags_list = [t.strip() for t in tags.split(",") if t.strip()] if tags else []
    new_tags = json.dumps(tags_list) if tags_list else None
    if existing.tags != new_tags:
        changes.append(("tags", existing.tags, new_tags))
        existing.tags = new_tags
    
    existing.updated_at = utcnow()
    
    # Update or create definition
    def_obj = next((d for d in existing.definitions if d.language == language), None)
    def_text = definition.strip() if definition else ""
    if def_obj:
        if def_obj.definition != def_text:
            changes.append((f"definition_{language}", def_obj.definition[:100] if def_obj.definition else "", def_text[:100]))
        def_obj.definition = def_text
        def_obj.example = example.strip() if example else None
        def_obj.source = source.strip() if source else None
        def_obj.updated_by = user.id
        def_obj.updated_at = utcnow()
    elif def_text:
        new_def = GlossaryDefinition(
            term_id=existing.id,
            language=language,
            definition=def_text,
            example=example.strip() if example else None,
            source=source.strip() if source else None,
            updated_by=user.id,
        )
        db.add(new_def)
        changes.append((f"definition_{language}", None, def_text[:100]))
    
    # Create history entries
    if changes:
        for field, old_val, new_val in changes:
            create_history_entry(db, existing, "updated", user.id, field, old_val, new_val)
    
    db.commit()
    
    return RedirectResponse(f"/glossary/term/{term_id}?lang={language}", status_code=302)


@router.post("/term/{term_id}/delete")
def delete_term(request: Request, term_id: int, db: Session = Depends(get_db)):
    """Delete a glossary term."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse("/login", status_code=302)
    
    term = db.get(GlossaryTerm, term_id)
    if not term:
        raise HTTPException(404, "Term not found")
    
    # Check permissions: admin can delete any, others can delete their own
    if user.role != "admin" and term.owner_id != user.id and term.created_by != user.id:
        raise HTTPException(403, "Permission denied")
    
    # Create audit entry before deletion
    from core.models import AuditLog
    db.add(AuditLog(
        user_id=user.id,
        action="Glossary: deleted term",
        entity_type="glossary_term",
        entity_id=str(term_id),
        description=term.term,
    ))
    
    # Delete related data (cascades handle most)
    from core.cascade import delete_object
    delete_object(db, term)
    db.commit()
    
    return RedirectResponse("/glossary/", status_code=302)


@router.post("/term/{term_id}/add-definition")
def add_definition(
    request: Request,
    term_id: int,
    language: str = Form(...),
    definition: str = Form(...),
    example: str = Form(""),
    source: str = Form(""),
    db: Session = Depends(get_db),
):
    """Add a new definition in a different language."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse("/login", status_code=302)
    
    term = db.get(GlossaryTerm, term_id)
    if not term:
        raise HTTPException(404, "Term not found")
    
    # Check permissions
    if user.role not in _GLOSSARY_WRITERS and term.owner_id != user.id:
        raise HTTPException(403, "Permission denied")
    
    # Check if definition already exists for this language
    existing_def = next((d for d in term.definitions if d.language == language), None)
    if existing_def:
        raise HTTPException(400, f"Definition already exists for {language.upper()}")
    
    # Create new definition
    new_def = GlossaryDefinition(
        term_id=term.id,
        language=language,
        definition=definition.strip(),
        example=example.strip() if example else None,
        source=source.strip() if source else None,
        updated_by=user.id,
    )
    db.add(new_def)
    
    # Update term timestamp
    term.updated_at = utcnow()
    
    # Create history entry
    create_history_entry(db, term, "updated", user.id, f"definition_{language}", None, definition.strip()[:100])
    
    db.commit()
    
    return RedirectResponse(f"/glossary/term/{term_id}?lang={language}", status_code=302)


@router.post("/term/{term_id}/import-wikipedia")
def import_wikipedia_definition(
    request: Request,
    term_id: int,
    language: str = Form(...),
    definition: str = Form(...),
    source: str = Form(""),
    db: Session = Depends(get_db),
):
    """Import a Wikipedia definition — creates or updates the definition for the language."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse("/login", status_code=302)
    
    term = db.get(GlossaryTerm, term_id)
    if not term:
        raise HTTPException(404, "Term not found")
    
    # Check permissions
    if user.role not in _GLOSSARY_WRITERS and term.owner_id != user.id:
        raise HTTPException(403, "Permission denied")
    
    existing_def = next((d for d in term.definitions if d.language == language), None)
    
    if existing_def:
        old_text = existing_def.definition or ""
        existing_def.definition = definition.strip()
        existing_def.source = source.strip() if source else existing_def.source
        existing_def.updated_by = user.id
        existing_def.updated_at = utcnow()
        create_history_entry(db, term, "updated", user.id, f"definition_{language}", old_text[:100], definition.strip()[:100])
    else:
        new_def = GlossaryDefinition(
            term_id=term.id,
            language=language,
            definition=definition.strip(),
            source=source.strip() if source else None,
            updated_by=user.id,
        )
        db.add(new_def)
        create_history_entry(db, term, "updated", user.id, f"definition_{language}", None, definition.strip()[:100])
    
    term.updated_at = utcnow()
    db.commit()
    
    return RedirectResponse(f"/glossary/term/{term_id}?lang={language}", status_code=302)



@router.post("/term/{term_id}/remove-relation/{relation_id}")
def remove_relation(request: Request, term_id: int, relation_id: int, db: Session = Depends(get_db)):
    """Remove a semantic relation."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse("/login", status_code=302)
    
    term = db.get(GlossaryTerm, term_id)
    if not term:
        raise HTTPException(404, "Term not found")
    
    # Check permissions
    if user.role not in _GLOSSARY_WRITERS and term.owner_id != user.id:
        raise HTTPException(403, "Permission denied")
    
    rel = db.get(GlossaryRelation, relation_id)
    if rel:
        # Get target for history
        target = db.get(GlossaryTerm, rel.target_term_id)
        target_name = target.term if target else "?"
        
        db.delete(rel)
        
        # Create history entry
        create_history_entry(db, term, "updated", user.id, "relation", f"{rel.relation_type} → {target_name}", None)
        
        db.commit()
    
    return RedirectResponse(f"/glossary/term/{term_id}", status_code=302)


# ══════════════════════════════════════════════
# STATUS WORKFLOW
# ══════════════════════════════════════════════

@router.post("/term/{term_id}/submit-validation")
def submit_for_validation(request: Request, term_id: int, db: Session = Depends(get_db)):
    """Submit a draft term for validation."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse("/login", status_code=302)
    
    term = db.get(GlossaryTerm, term_id)
    if not term:
        raise HTTPException(404, "Term not found")
    
    if term.status != "draft":
        raise HTTPException(400, "Only draft terms can be submitted")
    
    # Notify owner or admins
    if term.owner_id and term.owner_id != user.id:
        send_notification(db, term.owner_id, term.id, "validation_requested",
                         f"Validation requested for: {term.term}",
                         f"{user.display_name} has submitted this term for validation.")
    
    # Also notify admins
    admins = db.query(User).filter(User.role == "admin", User.id != user.id).all()
    for admin in admins:
        send_notification(db, admin.id, term.id, "validation_requested",
                         f"Validation requested for: {term.term}",
                         f"{user.display_name} has submitted this term for validation.")
    
    create_history_entry(db, term, "status_changed", user.id, "status", "draft", "pending_validation")
    
    db.commit()
    
    return RedirectResponse(f"/glossary/term/{term_id}", status_code=302)


@router.post("/term/{term_id}/validate")
def validate_term(request: Request, term_id: int, db: Session = Depends(get_db)):
    """Validate a term (admin/owner only)."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse("/login", status_code=302)
    
    term = db.get(GlossaryTerm, term_id)
    if not term:
        raise HTTPException(404, "Term not found")
    
    # Check permissions
    if user.role != "admin" and term.owner_id != user.id:
        raise HTTPException(403, "Only admin or owner can validate")
    
    old_status = term.status
    term.status = "validated"
    term.validator_id = user.id
    term.validated_at = utcnow()
    
    create_history_entry(db, term, "status_changed", user.id, "status", old_status, "validated")
    
    # Notify creator
    if term.created_by and term.created_by != user.id:
        send_notification(db, term.created_by, term.id, "validation_complete",
                         f"Term validated: {term.term}",
                         f"{user.display_name} has validated this term.")
    
    db.commit()
    
    return RedirectResponse(f"/glossary/term/{term_id}", status_code=302)


@router.post("/term/{term_id}/archive")
def archive_term(request: Request, term_id: int, db: Session = Depends(get_db)):
    """Archive a term."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse("/login", status_code=302)
    
    term = db.get(GlossaryTerm, term_id)
    if not term:
        raise HTTPException(404, "Term not found")
    
    if user.role != "admin" and term.owner_id != user.id:
        raise HTTPException(403, "Permission denied")
    
    old_status = term.status
    term.status = "archived"
    
    create_history_entry(db, term, "status_changed", user.id, "status", old_status, "archived")
    
    db.commit()
    
    return RedirectResponse(f"/glossary/term/{term_id}", status_code=302)


@router.post("/term/{term_id}/restore-status")
def restore_status(request: Request, term_id: int, target_status: str = Form("draft"), db: Session = Depends(get_db)):
    """Restore a term from archived status."""
    user = get_current_user(request, db)
    if not user or user.role != "admin":
        raise HTTPException(403, "Admin only")
    
    term = db.get(GlossaryTerm, term_id)
    if not term:
        raise HTTPException(404, "Term not found")
    
    if target_status not in ("draft", "validated"):
        target_status = "draft"
    
    old_status = term.status
    term.status = target_status
    
    create_history_entry(db, term, "status_changed", user.id, "status", old_status, target_status)
    
    db.commit()
    
    return RedirectResponse(f"/glossary/term/{term_id}", status_code=302)


# ══════════════════════════════════════════════
# SYNONYMS & ALIASES
# ══════════════════════════════════════════════

@router.post("/term/{term_id}/add-alias")
def add_alias(
    request: Request,
    term_id: int,
    alias_term: str = Form(...),
    alias_abbreviation: str = Form(""),
    db: Session = Depends(get_db),
):
    """Add an alias/synonym to a term."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse("/login", status_code=302)
    
    principal = db.get(GlossaryTerm, term_id)
    if not principal:
        raise HTTPException(404, "Term not found")
    if principal.principal_term_id:
        raise HTTPException(400, f"'{principal.term}' is itself an alias: add the alias to its main term")
    
    # Check if alias already exists
    existing = db.query(GlossaryTerm).filter(
        func.lower(GlossaryTerm.term) == alias_term.lower().strip()
    ).first()
    
    if existing:
        if existing.id == term_id:
            raise HTTPException(400, "A term cannot be an alias of itself")
        if existing.principal_term_id == term_id:
            # Already an alias of this term
            return RedirectResponse(f"/glossary/term/{term_id}", status_code=302)
        elif existing.principal_term_id:
            raise HTTPException(400, f"'{alias_term}' is already an alias of another term")
        else:
            # Merge: make existing term an alias
            db.query(GlossaryTerm).filter(GlossaryTerm.principal_term_id == existing.id).update(
                {"principal_term_id": term_id}, synchronize_session=False)     # its own aliases follow it
            existing.principal_term_id = term_id
            create_history_entry(db, existing, "updated", user.id, 
                               "principal_term_id", None, str(term_id))
    else:
        # Create new alias
        alias = GlossaryTerm(
            term=alias_term.strip(),
            term_type=principal.term_type,
            abbreviation=alias_abbreviation.strip() if alias_abbreviation else None,
            domain=principal.domain,
            status=principal.status,
            principal_term_id=term_id,
            created_by=user.id,
        )
        db.add(alias)
    
    db.commit()
    
    return RedirectResponse(f"/glossary/term/{term_id}", status_code=302)


@router.post("/term/{term_id}/remove-alias/{alias_id}")
def remove_alias(request: Request, term_id: int, alias_id: int, db: Session = Depends(get_db)):
    """Remove an alias from a term (delete it or make it independent)."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse("/login", status_code=302)
    
    alias = db.get(GlossaryTerm, alias_id)
    if not alias or alias.principal_term_id != term_id:
        raise HTTPException(404, "Alias not found")
    
    # Option: delete the alias entirely
    from core.cascade import delete_object
    delete_object(db, alias)
    db.commit()
    
    return RedirectResponse(f"/glossary/term/{term_id}", status_code=302)


# ══════════════════════════════════════════════
# RELATIONS (Graph)
# ══════════════════════════════════════════════

@router.post("/term/{term_id}/add-relation")
def add_relation(
    request: Request,
    term_id: int,
    target_term_id: int = Form(...),
    relation_type: str = Form("related_to"),
    description: str = Form(""),
    db: Session = Depends(get_db),
):
    """Add a relation to another term."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse("/login", status_code=302)
    
    source = db.get(GlossaryTerm, term_id)
    target = db.get(GlossaryTerm, target_term_id)
    
    if not source or not target:
        raise HTTPException(404, "Term not found")
    
    if term_id == target_term_id:
        raise HTTPException(400, "Cannot relate term to itself")
    
    # Check if relation already exists
    existing = db.query(GlossaryRelation).filter(
        GlossaryRelation.source_term_id == term_id,
        GlossaryRelation.target_term_id == target_term_id,
        GlossaryRelation.relation_type == relation_type,
    ).first()
    
    if existing:
        return RedirectResponse(f"/glossary/term/{term_id}", status_code=302)
    
    relation = GlossaryRelation(
        source_term_id=term_id,
        target_term_id=target_term_id,
        relation_type=relation_type,
        description=description.strip() if description else None,
        created_by=user.id,
    )
    db.add(relation)
    
    create_history_entry(db, source, "relation_added", user.id, 
                        "relation", None, f"{relation_type} -> {target.term}")
    
    db.commit()
    
    return RedirectResponse(f"/glossary/term/{term_id}", status_code=302)


@router.post("/relation/{relation_id}/delete")
def delete_relation(request: Request, relation_id: int, db: Session = Depends(get_db)):
    """Delete a relation."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse("/login", status_code=302)
    
    relation = db.get(GlossaryRelation, relation_id)
    if not relation:
        raise HTTPException(404, "Relation not found")
    
    term_id = relation.source_term_id
    source = db.get(GlossaryTerm, term_id)
    target = db.get(GlossaryTerm, relation.target_term_id)
    
    if source:
        create_history_entry(db, source, "relation_removed", user.id,
                           "relation", f"{relation.relation_type} -> {target.term if target else '?'}", None)
    
    db.delete(relation)
    db.commit()
    
    return RedirectResponse(f"/glossary/term/{term_id}", status_code=302)


@router.get("/graph-data", response_class=JSONResponse)
async def get_graph_data(request: Request, center_id: int = None, depth: int = 2,
                         db: Session = Depends(get_db)):
    """Get graph data for visualization (D3.js force graph)."""
    return await _build_graph(request, db, center_id, depth)


@router.get("/term/{term_id}/graph-data", response_class=JSONResponse)
async def get_term_graph_data(request: Request, term_id: int, depth: int = 2, db: Session = Depends(get_db)):
    """Get graph data centered on a specific term."""
    return await _build_graph(request, db, term_id, depth)


async def _build_graph(request: Request, db: Session, center_id: int = None, depth: int = 2):
    """Get graph data for visualization (D3.js force graph)."""
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Unauthorized"}, status_code=401)

    nodes = []
    seen_nodes: set = set()
    seen_links: set = set()  # deduplicate (source, target, type) tuples
    links = []

    def _add_node(term):
        """Register a term node (idempotent)."""
        if term.id in seen_nodes:
            return
        seen_nodes.add(term.id)
        nodes.append({
            "id": term.id,
            "term": term.term,
            "status": term.status,
            "domain": term.domain,
            "type": term.term_type,
        })

    def _add_link(source_id, target_id, rel_type):
        """Register a link (deduplicated)."""
        key = (source_id, target_id, rel_type)
        if key in seen_links:
            return
        seen_links.add(key)
        links.append({"source": source_id, "target": target_id, "type": rel_type})

    def add_term_to_graph(term_id, current_depth):
        if term_id in seen_nodes or current_depth > depth:
            return

        term = db.get(GlossaryTerm, term_id)
        if not term:
            return

        _add_node(term)

        # Outgoing relations — the reverse direction will be picked up naturally
        # when the target node is visited (it adds its own outgoing links).
        relations = db.query(GlossaryRelation).filter(
            GlossaryRelation.source_term_id == term_id
        ).all()
        for rel in relations:
            _add_link(term_id, rel.target_term_id, rel.relation_type)
            add_term_to_graph(rel.target_term_id, current_depth + 1)

        # Incoming relations — needed so that isolated targets that have no
        # outgoing edges of their own still appear connected to the center node.
        incoming = db.query(GlossaryRelation).filter(
            GlossaryRelation.target_term_id == term_id
        ).all()
        for rel in incoming:
            _add_link(rel.source_term_id, term_id, rel.relation_type)
            add_term_to_graph(rel.source_term_id, current_depth + 1)

    if center_id:
        add_term_to_graph(center_id, 0)
    else:
        # Full graph — seed from all known relations
        all_relations = db.query(GlossaryRelation).limit(500).all()
        for rel in all_relations:
            if rel.source_term_id not in seen_nodes:
                add_term_to_graph(rel.source_term_id, 0)
            if rel.target_term_id not in seen_nodes:
                add_term_to_graph(rel.target_term_id, 0)

    return {"nodes": nodes, "links": links}


# ══════════════════════════════════════════════
# HISTORY & RESTORE
# ══════════════════════════════════════════════

@router.get("/term/{term_id}/history", response_class=HTMLResponse)
def term_history(request: Request, term_id: int, db: Session = Depends(get_db)):
    """View term history with restore options."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse("/login", status_code=302)
    
    term = db.get(GlossaryTerm, term_id)
    if not term:
        raise HTTPException(404, "Term not found")
    
    history = db.query(GlossaryHistory).filter(
        GlossaryHistory.term_id == term_id
    ).order_by(GlossaryHistory.changed_at.desc()).all()
    
    # Parse snapshots
    history_data = []
    for h in history:
        changer = db.get(User, h.changed_by)
        snapshot = safe_json_field(h.snapshot, default=None)
        history_data.append({
            "entry": h,
            "changer": changer,
            "snapshot": snapshot,
        })
    
    return get_templates(request).TemplateResponse(request, "glossary/history.html", {"data_context": "dash", 
        "current_user": user,
        "term": term,
        "history": history_data,
        "can_restore": user.role == "admin",
    })


@router.post("/term/{term_id}/restore/{history_id}")
def restore_version(request: Request, term_id: int, history_id: int, db: Session = Depends(get_db)):
    """Restore a term to a previous version."""
    user = get_current_user(request, db)
    if not user or user.role != "admin":
        raise HTTPException(403, "Admin only")
    
    term = db.get(GlossaryTerm, term_id)
    history = db.get(GlossaryHistory, history_id)
    
    if not term or not history or history.term_id != term_id:
        raise HTTPException(404, "Not found")
    
    if not history.snapshot:
        raise HTTPException(400, "No snapshot available for this version")
    
    snapshot = safe_json_field(history.snapshot, default={})
    
    # Restore term fields
    term.term = snapshot.get("term", term.term)
    term.term_type = snapshot.get("term_type", term.term_type)
    term.abbreviation = snapshot.get("abbreviation")
    term.domain = snapshot.get("domain")
    term.status = snapshot.get("status", "draft")
    term.tags = snapshot.get("tags")
    term.updated_at = utcnow()
    
    # Restore definitions
    for def_data in snapshot.get("definitions", []):
        existing_def = next((d for d in term.definitions if d.language == def_data["language"]), None)
        if existing_def:
            existing_def.definition = def_data["definition"]
            existing_def.updated_by = user.id
            existing_def.updated_at = utcnow()
        else:
            new_def = GlossaryDefinition(
                term_id=term.id,
                language=def_data["language"],
                definition=def_data["definition"],
                updated_by=user.id,
            )
            db.add(new_def)
    
    # Create restore history entry
    restore_entry = GlossaryHistory(
        term_id=term.id,
        action="restored",
        changed_by=user.id,
        field_changed="all",
        old_value="version before restore",
        new_value=f"restored to version from {history.changed_at}",
        parent_history_id=history_id,
    )
    db.add(restore_entry)
    
    db.commit()
    
    return RedirectResponse(f"/glossary/term/{term_id}", status_code=302)


# ══════════════════════════════════════════════
# COMMENTS & COLLABORATION
# ══════════════════════════════════════════════

@router.post("/term/{term_id}/comment")
def add_comment(
    request: Request,
    term_id: int,
    comment_type: str = Form("comment"),
    content: str = Form(...),
    parent_comment_id: int = Form(None),
    suggested_change: str = Form(""),
    db: Session = Depends(get_db),
):
    """Add a comment or suggestion to a term."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse("/login", status_code=302)
    
    term = db.get(GlossaryTerm, term_id)
    if not term:
        raise HTTPException(404, "Term not found")
    
    comment = GlossaryComment(
        term_id=term_id,
        author_id=user.id,
        comment_type=comment_type,
        content=content.strip(),
        parent_comment_id=parent_comment_id if parent_comment_id else None,
        suggested_change=suggested_change.strip() if suggested_change else None,
        suggestion_status="pending" if comment_type == "suggestion" else None,
    )
    db.add(comment)
    
    # Notify term owner
    if term.owner_id and term.owner_id != user.id:
        send_notification(db, term.owner_id, term.id, "comment_added",
                         f"New {comment_type} on: {term.term}",
                         f"{user.display_name}: {content[:100]}...")
    
    db.commit()
    
    return RedirectResponse(f"/glossary/term/{term_id}#comments", status_code=302)


@router.post("/comment/{comment_id}/resolve")
def resolve_comment(
    request: Request,
    comment_id: int,
    accept: bool = Form(False),
    db: Session = Depends(get_db),
):
    """Resolve a comment or suggestion."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse("/login", status_code=302)
    
    comment = db.get(GlossaryComment, comment_id)
    if not comment:
        raise HTTPException(404, "Comment not found")
    
    term = db.get(GlossaryTerm, comment.term_id)
    
    # Check permissions
    if user.role not in ("admin",) and term.owner_id != user.id:
        raise HTTPException(403, "Permission denied")
    
    comment.resolved_at = utcnow()
    comment.resolved_by = user.id
    
    if comment.comment_type == "suggestion":
        comment.suggestion_status = "accepted" if accept else "rejected"
    
    db.commit()
    
    return RedirectResponse(f"/glossary/term/{comment.term_id}#comments", status_code=302)


# ══════════════════════════════════════════════
# EXCEL IMPORT
# ══════════════════════════════════════════════

@router.get("/import/owl", response_class=HTMLResponse)
def import_owl_form(request: Request, db: Session = Depends(get_db)):
    """Wizard for importing OWL/RDF/SKOS ontologies as glossary terms."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse("/login", status_code=302)

    return get_templates(request).TemplateResponse(request, "glossary/import_owl.html", {
        "current_user": user,
    })


@router.post("/import/owl/upload", response_class=JSONResponse)
async def upload_owl_file(request: Request, file: UploadFile = File(...), db: Session = Depends(get_db)):
    """Upload an ontology file and return the server-side path for parsing."""
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Unauthorized"}, status_code=401)

    # Validate extension
    allowed_ext = {".owl", ".rdf", ".ttl", ".nt", ".jsonld", ".xml", ".json"}
    ext = os.path.splitext(file.filename)[1].lower()
    if ext not in allowed_ext:
        return JSONResponse(
            {"error": f"Unsupported file type: {ext}. Allowed: {', '.join(sorted(allowed_ext))}"},
            status_code=400,
        )

    # Save to temp directory
    import tempfile
    upload_dir = os.path.join(tempfile.gettempdir(), "strada_owl_uploads")
    os.makedirs(upload_dir, exist_ok=True)

    # Use a safe filename with timestamp — strip directory components
    safe_basename = os.path.basename(file.filename).replace("..", "") or "ontology"
    safe_name = f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{safe_basename}"
    filepath = os.path.join(upload_dir, safe_name)

    content = await read_upload(file)
    # FIX: enforce max OWL file size (20 MB)
    if len(content) > 20 * 1024 * 1024:
        return JSONResponse({"error": "File too large — max 20 MB for ontology uploads"}, status_code=413)
    with open(filepath, "wb") as f:
        f.write(content)

    return {
        "filepath": filepath,
        "filename": file.filename,
        "size": len(content),
    }



@router.post("/import/owl/taxonomy-incremental", response_class=JSONResponse)
def import_owl_taxonomy_incremental(request: Request, filepath: str = Form(...), db: Session = Depends(get_db)):
    """
    Incremental DOM taxonomy update from an already-uploaded OWL file.
    Unlike the full re-import (which skips if nodes exist), this endpoint:
        - Adds new nodes
        - Updates changed labels/definitions
        - Deprecates removed nodes (preserves signal anchors)
    """
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Unauthorized"}, status_code=401)
    if user.role != "admin":
        return JSONResponse({"error": "Admin only"}, status_code=403)

    # FIX: validate filepath stays within the expected OWL upload temp directory
    import tempfile as _tmpmod
    _owl_upload_dir = os.path.realpath(os.path.join(_tmpmod.gettempdir(), "strada_owl_uploads"))
    _resolved = os.path.realpath(filepath)
    if not _resolved.startswith(_owl_upload_dir + os.sep):
        return JSONResponse({"error": "Invalid file path"}, status_code=400)

    if not os.path.exists(filepath):
        return JSONResponse({"error": "File not found on server"}, status_code=404)

    try:
        from core.taxonomy import load_taxonomy_incremental
        result = load_taxonomy_incremental(db, filepath)
        db.commit()
        return {"data": result, "status": "ok"}
    except Exception as e:
        db.rollback()
        import logging; logging.getLogger("strada.glossary").exception("taxonomy reload failed")
        return JSONResponse({"error": "Taxonomy reload failed — check server logs"}, status_code=500)
    finally:
        db.close()


@router.get("/import", response_class=HTMLResponse)
def import_form(request: Request, db: Session = Depends(get_db)):
    """Form for importing glossary from Excel."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse("/login", status_code=302)
    
    # Get recent imports
    recent_imports = db.query(GlossaryImportBatch).filter(
        GlossaryImportBatch.user_id == user.id
    ).order_by(GlossaryImportBatch.created_at.desc()).limit(10).all()
    
    # Get existing domains for dropdown
    all_domains = db.query(GlossaryTerm.domain).filter(
        GlossaryTerm.domain != None,
        GlossaryTerm.domain != ""
    ).distinct().all()
    domains = sorted(set(d[0] for d in all_domains if d[0]))
    
    # Get users for owner dropdown
    from core.models import User
    users = db.query(User).filter(User.active == True).order_by(User.display_name).all()
    
    return get_templates(request).TemplateResponse(request, "glossary/import.html", {
        "current_user": user,
        "recent_imports": recent_imports,
        "languages": GLOSSARY_LANGUAGES,
        "domains": domains,
        "users": users,
    })


@router.post("/import/preview")
async def import_preview(
    request: Request,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    """Preview imported data before committing."""
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Unauthorized"}, status_code=401)
    
    import pandas as pd
    import io
    
    content = await read_upload(file)
    filename = file.filename.lower()
    
    try:
        if filename.endswith('.xlsx') or filename.endswith('.xls'):
            df = pd.read_excel(io.BytesIO(content))
        elif filename.endswith('.csv'):
            df = pd.read_csv(io.BytesIO(content))
        else:
            return JSONResponse({"error": "Unsupported file type"}, status_code=400)
        
        # Get columns
        columns = list(df.columns)
        
        # Preview first 10 rows
        preview = df.head(10).fillna("").to_dict(orient="records")
        
        # Detect potential column mappings
        suggested_mapping = {}
        for col in columns:
            col_lower = col.lower()
            if "term" in col_lower and "type" not in col_lower:
                suggested_mapping["term"] = col
            elif "definition" in col_lower or "description" in col_lower:
                suggested_mapping["definition"] = col
            elif "domain" in col_lower or "category" in col_lower or "department" in col_lower:
                suggested_mapping["domain"] = col
            elif "owner" in col_lower:
                suggested_mapping["owner"] = col
            elif "abbreviation" in col_lower or "acronym" in col_lower or "abbr" in col_lower:
                suggested_mapping["abbreviation"] = col
            elif "tag" in col_lower:
                suggested_mapping["tags"] = col
            elif "example" in col_lower:
                suggested_mapping["example"] = col
            elif "source" in col_lower or "reference" in col_lower:
                suggested_mapping["source"] = col
        
        return JSONResponse({
            "columns": columns,
            "preview": preview,
            "row_count": len(df),
            "suggested_mapping": suggested_mapping,
        })
        
    except Exception as e:
        return JSONResponse({"error": "Invalid request — check import file format"}, status_code=400)


@router.post("/import/execute")
async def execute_import(
    request: Request,
    file: UploadFile = File(...),
    mapping: str = Form(...),
    language: str = Form("en"),
    default_status: str = Form("draft"),
    merge_mode: str = Form("skip"),  # skip, update, create_alias
    default_domain: str = Form(""),
    default_owner_id: str = Form(""),
    default_term_type: str = Form("vocabulary"),
    db: Session = Depends(get_db),
):
    """Execute the glossary import."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse("/login", status_code=302)
    
    import pandas as pd
    import io
    
    content = await read_upload(file)
    filename = file.filename.lower()
    
    try:
        column_mapping = safe_json_field(mapping, default={}, expect_type=dict)
        if not isinstance(column_mapping, dict):
            raise ValueError("mapping must be a JSON object")
    except (ValueError, TypeError) as e:
        raise HTTPException(400, f"Invalid column mapping: {e}")
    
    # Parse default owner
    owner_id = int(default_owner_id) if default_owner_id and default_owner_id.strip() else user.id
    
    try:
        if filename.endswith('.xlsx') or filename.endswith('.xls'):
            df = pd.read_excel(io.BytesIO(content))
        elif filename.endswith('.csv'):
            df = pd.read_csv(io.BytesIO(content))
        else:
            raise HTTPException(400, "Unsupported file type")
        
        # Create import batch record
        batch = GlossaryImportBatch(
            user_id=user.id,
            filename=file.filename,
            file_type=filename.split('.')[-1],
            column_mapping=json.dumps(column_mapping),
            total_rows=len(df),
            status="processing",
        )
        db.add(batch)
        db.flush()
        
        imported = 0
        updated = 0
        skipped = 0
        conflicts = []
        
        for idx, row in df.iterrows():
            term_val = str(row.get(column_mapping.get("term", ""), "")).strip()
            if not term_val:
                skipped += 1
                continue
            
            # Get domain from file or use default
            file_domain = str(row.get(column_mapping.get("domain", ""), "")).strip() if column_mapping.get("domain") else ""
            term_domain = file_domain if file_domain else (default_domain.strip() if default_domain else None)
            
            # Check for existing term
            existing = db.query(GlossaryTerm).filter(
                func.lower(GlossaryTerm.term) == term_val.lower()
            ).first()
            
            if existing:
                if merge_mode == "skip":
                    skipped += 1
                    conflicts.append({"row": idx + 2, "term": term_val, "reason": "exists"})
                    continue
                elif merge_mode == "update":
                    # Update existing term
                    if term_domain:
                        existing.domain = term_domain
                    if column_mapping.get("abbreviation") and row.get(column_mapping["abbreviation"]):
                        existing.abbreviation = str(row[column_mapping["abbreviation"]]).strip()
                    
                    # Update definition
                    def_col = column_mapping.get("definition", "")
                    def_text = str(row.get(def_col, "")).strip() if def_col else ""
                    
                    if def_text:
                        def_obj = next((d for d in existing.definitions if d.language == language), None)
                        if def_obj:
                            def_obj.definition = def_text
                            def_obj.updated_by = user.id
                        else:
                            new_def = GlossaryDefinition(
                                term_id=existing.id,
                                language=language,
                                definition=def_text,
                                updated_by=user.id,
                            )
                            db.add(new_def)
                    
                    updated += 1
                    continue
                elif merge_mode == "create_alias":
                    # Create as alias
                    alias = GlossaryTerm(
                        term=term_val,
                        principal_term_id=existing.id,
                        status=existing.status,
                        created_by=user.id,
                    )
                    db.add(alias)
                    imported += 1
                    continue
            
            # Create new term
            new_term = GlossaryTerm(
                term=term_val,
                term_type=default_term_type,
                abbreviation=str(row.get(column_mapping.get("abbreviation", ""), "")).strip() or None,
                domain=term_domain,
                owner_id=owner_id,
                status=default_status,
                created_by=user.id,
            )
            
            # Tags
            tags_val = str(row.get(column_mapping.get("tags", ""), "")).strip()
            if tags_val:
                tags_list = [t.strip() for t in tags_val.split(",") if t.strip()]
                new_term.tags = json.dumps(tags_list) if tags_list else None
            
            db.add(new_term)
            db.flush()
            
            # Add definition
            def_col = column_mapping.get("definition", "")
            def_text = str(row.get(def_col, "")).strip() if def_col else ""
            
            if def_text:
                new_def = GlossaryDefinition(
                    term_id=new_term.id,
                    language=language,
                    definition=def_text,
                    example=str(row.get(column_mapping.get("example", ""), "")).strip() or None,
                    source=str(row.get(column_mapping.get("source", ""), "")).strip() or None,
                    updated_by=user.id,
                )
                db.add(new_def)
            
            # Create history
            create_history_entry(db, new_term, "created", user.id)
            
            imported += 1
        
        # Update batch record
        batch.imported_count = imported
        batch.updated_count = updated
        batch.skipped_count = skipped
        batch.conflict_count = len(conflicts)
        batch.conflicts = json.dumps(conflicts) if conflicts else None
        batch.status = "completed"
        batch.completed_at = utcnow()
        
        db.commit()
        
        return RedirectResponse(f"/glossary/import/result/{batch.id}", status_code=302)
        
    except Exception as e:
        db.rollback()
        raise HTTPException(400, f"Import failed: {str(e)}")


@router.get("/import/result/{batch_id}", response_class=HTMLResponse)
def import_result(request: Request, batch_id: int, db: Session = Depends(get_db)):
    """Show import results."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse("/login", status_code=302)
    
    batch = db.get(GlossaryImportBatch, batch_id)
    if not batch:
        raise HTTPException(404, "Import batch not found")
    
    conflicts = safe_json_field(batch.conflicts, default=[], expect_type=list)
    
    return get_templates(request).TemplateResponse(request, "glossary/import_result.html", {
        "current_user": user,
        "batch": batch,
        "conflicts": conflicts,
    })


# ══════════════════════════════════════════════
# NOTIFICATIONS
# ══════════════════════════════════════════════

@router.get("/notifications", response_class=HTMLResponse)
def notifications_list(request: Request, db: Session = Depends(get_db)):
    """List user notifications."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse("/login", status_code=302)
    
    notifications = db.query(GlossaryNotification).filter(
        GlossaryNotification.user_id == user.id
    ).order_by(GlossaryNotification.created_at.desc()).limit(100).all()
    
    return get_templates(request).TemplateResponse(request, "glossary/notifications.html", {
        "current_user": user,
        "notifications": notifications,
    })


@router.post("/notifications/{notif_id}/read")
def mark_notification_read(request: Request, notif_id: int, db: Session = Depends(get_db)):
    """Mark a notification as read."""
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Unauthorized"}, status_code=401)
    
    notif = db.get(GlossaryNotification, notif_id)
    if notif and notif.user_id == user.id:
        notif.read = True
        notif.read_at = utcnow()
        db.commit()
    
    return JSONResponse({"ok": True})


@router.post("/notifications/mark-all-read")
def mark_all_read(request: Request, db: Session = Depends(get_db)):
    """Mark all notifications as read."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse("/login", status_code=302)
    
    db.query(GlossaryNotification).filter(
        GlossaryNotification.user_id == user.id,
        GlossaryNotification.read == False
    ).update({"read": True, "read_at": utcnow()})
    db.commit()
    
    return RedirectResponse("/glossary/notifications", status_code=302)


# ══════════════════════════════════════════════
# API ENDPOINTS (for AJAX/search)
# ══════════════════════════════════════════════

@router.get("/api/letter/{letter}", response_class=JSONResponse)
def api_terms_by_letter(
    request: Request,
    letter: str,
    domain: str = "",
    status: str = "",
    q: str = "",
    tag: str = "",
    lang: str = "en",
    active_domains: str = "",  # comma-separated list passed from JS — overrides cookie logic,
    db: Session = Depends(get_db),
):
    """Load terms for a specific letter (AJAX lazy-load)."""
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Unauthorized"}, status_code=401)

    from sqlalchemy.orm import joinedload

    query = db.query(GlossaryTerm).options(
        joinedload(GlossaryTerm.definitions)
    ).filter(
        GlossaryTerm.principal_term_id == None,
    )

    # Letter filter
    letter = letter.upper()
    if letter == '#':
        # Non-alpha first char
        query = query.filter(~func.upper(func.substr(GlossaryTerm.term, 1, 1)).between('A', 'Z'))
    else:
        query = query.filter(func.upper(func.substr(GlossaryTerm.term, 1, 1)) == letter)

    # Domain filtering — prefer explicit active_domains param (passed from JS),
    # fall back to cookie-based project context for backward compat.
    if domain:
        query = query.filter(GlossaryTerm.domain == domain)
    elif active_domains:
        # Explicit comma-separated list passed from the page JS
        domains_list = [d.strip() for d in active_domains.split(',') if d.strip()]
        if domains_list:
            query = query.filter(GlossaryTerm.domain.in_(domains_list))
    else:
        # Fallback: use last_project_id cookie
        last_project_id = request.cookies.get("last_project_id")
        if last_project_id:
            try:
                pid = int(last_project_id)
                rows = db.query(ProjectGlossaryDomain.domain).filter(
                    ProjectGlossaryDomain.project_id == pid
                ).all()
                cookie_domains = [r[0] for r in rows]
                if cookie_domains:
                    query = query.filter(GlossaryTerm.domain.in_(cookie_domains))
            except (ValueError, TypeError):
                pass

    if status and status in GLOSSARY_STATUSES:
        query = query.filter(GlossaryTerm.status == status)

    if q:
        search_pattern = f"%{q}%"
        query = query.outerjoin(GlossaryDefinition).filter(
            or_(
                GlossaryTerm.term.ilike(search_pattern),
                GlossaryTerm.abbreviation.ilike(search_pattern),
                GlossaryDefinition.definition.ilike(search_pattern),
            )
        ).distinct()

    if tag:
        query = query.filter(GlossaryTerm.tags.contains(f'"{tag}"'))

    terms = query.order_by(GlossaryTerm.term).all()

    results = []
    for t in terms:
        defn = next((d for d in t.definitions if d.language == lang), None)
        if not defn and t.definitions:
            defn = t.definitions[0]
        results.append({
            "id": t.id,
            "term": t.term,
            "abbreviation": t.abbreviation,
            "status": t.status,
            "domain": t.domain,
            "definition": (defn.definition[:120] + "…" if len(defn.definition) > 120 else defn.definition) if defn else None,
        })

    return {"results": results, "count": len(results)}


@router.get("/api/search", response_class=JSONResponse)
def api_search(request: Request, q: str = "", limit: int = 20, domains: str = "", db: Session = Depends(get_db)):
    """Quick search API for autocomplete. Optional domains filter (comma-separated)."""
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Unauthorized"}, status_code=401)
    
    if not q or len(q) < 2:
        return {"results": []}
    
    query = db.query(GlossaryTerm).filter(
        or_(
            GlossaryTerm.term.ilike(f"%{q}%"),
            GlossaryTerm.abbreviation.ilike(f"%{q}%"),
        ),
        GlossaryTerm.principal_term_id == None,
    )

    # Filter by project domains if provided
    if domains:
        domain_list = [d.strip() for d in domains.split(",") if d.strip()]
        if domain_list:
            query = query.filter(GlossaryTerm.domain.in_(domain_list))

    terms = query.limit(limit).all()
    
    results = []
    for t in terms:
        results.append({
            "id": t.id,
            "term": t.term,
            "abbreviation": t.abbreviation,
            "status": t.status,
            "domain": t.domain,
        })
    
    return {"results": results}


@router.get("/api/term/{term_id}", response_class=JSONResponse)
def api_term_detail(request: Request, term_id: int, db: Session = Depends(get_db)):
    """Get term details as JSON."""
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Unauthorized"}, status_code=401)
    
    term = db.get(GlossaryTerm, term_id)
    if not term:
        return JSONResponse({"error": "Not found"}, status_code=404)
    
    definitions = {}
    for d in term.definitions:
        definitions[d.language] = {
            "definition": d.definition,
            "example": d.example,
            "source": d.source,
        }
    
    return {
        "id": term.id,
        "term": term.term,
        "term_type": term.term_type,
        "abbreviation": term.abbreviation,
        "domain": term.domain,
        "status": term.status,
        "tags": safe_json_field(term.tags, default=[], expect_type=list),
        "definitions": definitions,
        "owner_id": term.owner_id,
    }
