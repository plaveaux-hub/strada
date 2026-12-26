"""
Term CRUD and search service.

All functions are pure: take a Session, return data. No HTTP concerns.
"""
from core.timeutil import utcnow

import json
from core.ai_json import safe_json_field
from typing import Optional, List, Dict, Any, Tuple

from sqlalchemy.orm import Session
from sqlalchemy import or_, func

from ..models import (
    GlossaryTerm, GlossaryDefinition, GlossaryRelation,
    GLOSSARY_STATUSES,
)


def create_term(
    db: Session,
    *,
    tenant_id: str,
    term: str,
    term_type: str = "vocabulary",
    abbreviation: str = None,
    domain: str = None,
    owner_id: int = None,
    tags: List[str] = None,
    created_by: int,
) -> GlossaryTerm:
    """Create a new glossary term. Returns the created term."""
    new_term = GlossaryTerm(
        tenant_id=tenant_id,
        term=term.strip(),
        term_type=term_type,
        abbreviation=abbreviation.strip() if abbreviation else None,
        domain=domain.strip() if domain else None,
        owner_id=owner_id or created_by,
        status="draft",
        tags=json.dumps(tags) if tags else None,
        created_by=created_by,
    )
    db.add(new_term)
    db.flush()  # Get ID without committing
    return new_term


def get_term(db: Session, term_id: int, tenant_id: str = None) -> Optional[GlossaryTerm]:
    """Get a term by ID, optionally filtered by tenant."""
    query = db.query(GlossaryTerm).filter(GlossaryTerm.id == term_id)
    if tenant_id:
        query = query.filter(GlossaryTerm.tenant_id == tenant_id)
    return query.first()


def get_term_detail(db: Session, term: GlossaryTerm, lang: str = "en") -> Dict[str, Any]:
    """
    Build a full context dict for a glossary term.
    Includes definition, aliases, relations, tags, counts.
    """
    definition = next((d for d in term.definitions if d.language == lang), None)
    if not definition and term.definitions:
        definition = term.definitions[0]

    aliases = db.query(GlossaryTerm).filter(
        GlossaryTerm.principal_term_id == term.id
    ).all()

    outgoing = db.query(GlossaryRelation).filter(
        GlossaryRelation.source_term_id == term.id
    ).all()
    incoming = db.query(GlossaryRelation).filter(
        GlossaryRelation.target_term_id == term.id
    ).all()

    all_relations = []
    for r in outgoing:
        r.direction = "outgoing"
        all_relations.append(r)
    for r in incoming:
        r.direction = "incoming"
        all_relations.append(r)

    relations_grouped = {}
    for r in all_relations:
        if r.relation_type not in relations_grouped:
            relations_grouped[r.relation_type] = []
        relations_grouped[r.relation_type].append(r)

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


def list_terms(
    db: Session,
    tenant_id: str,
    *,
    q: str = "",
    status: str = "",
    domain: str = "",
    tag: str = "",
    lang: str = "en",
) -> Tuple[Dict[str, list], int]:
    """
    List glossary terms grouped by first letter.
    Returns (terms_by_letter, total_count).
    """
    query = db.query(GlossaryTerm).filter(
        GlossaryTerm.tenant_id == tenant_id,
        GlossaryTerm.principal_term_id == None,
    )

    if q:
        pattern = f"%{q}%"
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

    if tag:
        query = query.filter(GlossaryTerm.tags.contains(f'"{tag}"'))

    all_terms = query.order_by(GlossaryTerm.term).all()
    total = len(all_terms)

    terms_by_letter = {}
    for t in all_terms:
        first_char = t.term[0].upper() if t.term else '#'
        if not first_char.isalpha():
            first_char = '#'

        if first_char not in terms_by_letter:
            terms_by_letter[first_char] = []

        definition = next((d for d in t.definitions if d.language == lang), None)
        if not definition and t.definitions:
            definition = t.definitions[0]

        terms_by_letter[first_char].append({"term": t, "definition": definition})

    # Sort letters, # at end
    sorted_letters = sorted([l for l in terms_by_letter.keys() if l != '#'])
    if '#' in terms_by_letter:
        sorted_letters.append('#')
    terms_by_letter = {l: terms_by_letter[l] for l in sorted_letters}

    return terms_by_letter, total


def search_terms(
    db: Session,
    tenant_id: str,
    q: str,
    limit: int = 20,
) -> List[Dict[str, Any]]:
    """Quick search for autocomplete. Returns list of term summaries."""
    if not q or len(q) < 2:
        return []

    terms = db.query(GlossaryTerm).filter(
        GlossaryTerm.tenant_id == tenant_id,
        GlossaryTerm.principal_term_id == None,
        or_(
            GlossaryTerm.term.ilike(f"%{q}%"),
            GlossaryTerm.abbreviation.ilike(f"%{q}%"),
        ),
    ).limit(limit).all()

    return [
        {
            "id": t.id,
            "term": t.term,
            "abbreviation": t.abbreviation,
            "status": t.status,
            "domain": t.domain,
        }
        for t in terms
    ]


def update_term(
    db: Session,
    term: GlossaryTerm,
    *,
    user_id: int,
    updates: Dict[str, Any],
    lang: str = "en",
) -> List[Tuple[str, Any, Any]]:
    """
    Update term fields and definition. Returns list of (field, old_val, new_val) changes.
    Does NOT commit — caller is responsible.
    """
    changes = []

    field_map = {
        "term": ("term", lambda v: v.strip()),
        "term_type": ("term_type", lambda v: v),
        "abbreviation": ("abbreviation", lambda v: v.strip() if v else None),
        "domain": ("domain", lambda v: v.strip() if v else None),
        "owner_id": ("owner_id", lambda v: int(v) if v else None),
    }

    for key, (attr, transform) in field_map.items():
        if key in updates:
            new_val = transform(updates[key])
            old_val = getattr(term, attr)
            if old_val != new_val:
                changes.append((attr, str(old_val), str(new_val)))
                setattr(term, attr, new_val)

    # Tags
    if "tags" in updates:
        raw = updates["tags"]
        tags_list = [t.strip() for t in raw.split(",") if t.strip()] if raw else []
        new_tags = json.dumps(tags_list) if tags_list else None
        if term.tags != new_tags:
            changes.append(("tags", term.tags, new_tags))
            term.tags = new_tags

    term.updated_at = utcnow()

    # Definition update
    if "definition" in updates:
        def_text = updates["definition"].strip() if updates.get("definition") else ""
        example = updates.get("example", "").strip()
        source = updates.get("source", "").strip()

        def_obj = next((d for d in term.definitions if d.language == lang), None)
        if def_obj:
            if def_obj.definition != def_text:
                changes.append((f"definition_{lang}", (def_obj.definition or "")[:100], def_text[:100]))
            def_obj.definition = def_text
            def_obj.example = example or None
            def_obj.source = source or None
            def_obj.updated_by = user_id
            def_obj.updated_at = utcnow()
        elif def_text:
            new_def = GlossaryDefinition(
                term_id=term.id,
                language=lang,
                definition=def_text,
                example=example or None,
                source=source or None,
                updated_by=user_id,
            )
            db.add(new_def)
            changes.append((f"definition_{lang}", None, def_text[:100]))

    return changes


def delete_term(db: Session, term: GlossaryTerm) -> None:
    """Delete a term and all cascaded data."""
    from core.cascade import delete_object
    delete_object(db, term)


def get_all_domains(db: Session, tenant_id: str) -> List[str]:
    """Get sorted list of unique domains."""
    rows = db.query(GlossaryTerm.domain).filter(
        GlossaryTerm.tenant_id == tenant_id,
        GlossaryTerm.domain != None,
        GlossaryTerm.domain != "",
    ).distinct().all()
    return sorted(set(d[0] for d in rows if d[0]))


def get_all_tags(db: Session, tenant_id: str) -> List[str]:
    """Get sorted list of all unique tags."""
    all_tags = set()
    for row in db.query(GlossaryTerm.tags).filter(
        GlossaryTerm.tenant_id == tenant_id,
        GlossaryTerm.tags != None,
    ).all():
        if row[0]:
            try:
                all_tags.update(safe_json_field(row[0], default=[], expect_type=list))
            except (json.JSONDecodeError, TypeError):
                pass
    return sorted(all_tags)


def get_status_counts(db: Session, tenant_id: str) -> Dict[str, int]:
    """Get count of terms per status."""
    result = {}
    for s in GLOSSARY_STATUSES:
        result[s] = db.query(GlossaryTerm).filter(
            GlossaryTerm.tenant_id == tenant_id,
            GlossaryTerm.status == s,
            GlossaryTerm.principal_term_id == None,
        ).count()
    return result


def detect_synonyms(
    db: Session, tenant_id: str, term_text: str, exclude_id: int = None
) -> List[GlossaryTerm]:
    """Find potential synonyms by exact match on term or abbreviation."""
    term_lower = term_text.lower().strip()
    query = db.query(GlossaryTerm).filter(
        GlossaryTerm.tenant_id == tenant_id,
        or_(
            func.lower(GlossaryTerm.term) == term_lower,
            func.lower(GlossaryTerm.abbreviation) == term_lower,
        ),
    )
    if exclude_id:
        query = query.filter(GlossaryTerm.id != exclude_id)
    return query.all()
