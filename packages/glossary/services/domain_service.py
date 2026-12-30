"""
Glossary domain service.

Manages project domain activation (which glossary domains are relevant
for a project) and cross-domain term lookup.

The 'domain' field on GlossaryTerm is the natural grouping mechanism.
Examples: "DOM", "DAMA", "ERA" (European Railways).
A project activates domains to form its glossary collection.
"""

from typing import List, Dict, Any

from sqlalchemy.orm import Session
from sqlalchemy import func

from ..models import GlossaryTerm, ProjectGlossaryDomain

# DOM is always included — it's the foundational vocabulary
SYSTEM_DOMAIN = "DOM"


def share_between_domains(items: list, limit: int, domain_of, rank_of=None) -> list:
    """
    The first ``limit`` items, no domain being crowded out by a larger one of the same rank: the lowest rank first
    (by default DOM, then the others), then one item of each domain in turn. Within a domain, the order received
    is kept.
    """
    rank_of = rank_of or (lambda item: domain_of(item) != SYSTEM_DOMAIN)
    ranks: Dict[Any, Dict[Any, list]] = {}
    for item in items:
        ranks.setdefault(rank_of(item), {}).setdefault(domain_of(item), []).append(item)
    chosen: list = []
    for rank in sorted(ranks):
        rows = ranks[rank].values()
        for i in range(max(map(len, rows))):
            chosen.extend(r[i] for r in rows if i < len(r))
            if len(chosen) >= limit:
                return chosen[:limit]
    return chosen


# ── Domain catalog ──

def list_all_domains(db: Session, tenant_id: str = "default") -> List[Dict[str, Any]]:
    """
    List all distinct domains in the glossary with term counts.
    Returns [{domain, term_count, is_system}].
    """
    rows = (
        db.query(
            GlossaryTerm.domain,
            func.count(GlossaryTerm.id).label("cnt"),
        )
        .filter(
            GlossaryTerm.tenant_id == tenant_id,
            GlossaryTerm.domain != None,
            GlossaryTerm.domain != "",
            GlossaryTerm.principal_term_id == None,
        )
        .group_by(GlossaryTerm.domain)
        .order_by(GlossaryTerm.domain)
        .all()
    )
    return [
        {
            "domain": r[0],
            "term_count": r[1],
            "is_system": r[0] == SYSTEM_DOMAIN,
        }
        for r in rows
    ]


# ── Project domain activation ──

def get_project_domains(db: Session, project_id: int) -> List[str]:
    """Get domain names activated for a project."""
    rows = (
        db.query(ProjectGlossaryDomain.domain)
        .filter(ProjectGlossaryDomain.project_id == project_id)
        .order_by(ProjectGlossaryDomain.domain)
        .all()
    )
    return [r[0] for r in rows]


def activate_domain(
    db: Session,
    project_id: int,
    domain: str,
    user_id: int = None,
) -> bool:
    """Activate a domain for a project. Returns False if already active."""
    domain = domain.strip()
    existing = (
        db.query(ProjectGlossaryDomain)
        .filter(
            ProjectGlossaryDomain.project_id == project_id,
            ProjectGlossaryDomain.domain == domain,
        )
        .first()
    )
    if existing:
        return False

    db.add(ProjectGlossaryDomain(
        project_id=project_id,
        domain=domain,
        activated_by=user_id,
    ))
    return True


def deactivate_domain(db: Session, project_id: int, domain: str) -> bool:
    """
    Deactivate a domain for a project. Returns False if it's the system domain.

    The relations of its terms stay: they belong to the glossary, which every project shares, and a project
    only shows those between terms of its active domains (relation_service).
    """
    if domain == SYSTEM_DOMAIN:
        return False

    deleted = (
        db.query(ProjectGlossaryDomain)
        .filter(
            ProjectGlossaryDomain.project_id == project_id,
            ProjectGlossaryDomain.domain == domain,
        )
        .delete()
    )
    return deleted > 0


def ensure_project_default_domains(db: Session, project_id: int):
    """Ensure DOM is activated for a project."""
    activate_domain(db, project_id, SYSTEM_DOMAIN)


# ── Cross-domain term lookup ──

def cross_domain_search(
    db: Session,
    *,
    tenant_id: str,
    term_text: str,
    exclude_domains: List[str] = None,
    lang: str = "en",
    limit: int = 10,
) -> List[Dict[str, Any]]:
    """
    Search for a term across domains NOT in the excluded list.
    Used for "This term exists in other domains" suggestions.
    """
    q = (
        db.query(GlossaryTerm)
        .filter(
            GlossaryTerm.tenant_id == tenant_id,
            GlossaryTerm.principal_term_id == None,
            func.lower(GlossaryTerm.term) == term_text.lower().strip(),
        )
    )

    if exclude_domains:
        q = q.filter(~GlossaryTerm.domain.in_(exclude_domains))

    terms = q.limit(limit).all()

    results = []
    for t in terms:
        definition = next((d for d in t.definitions if d.language == lang), None)
        if not definition and t.definitions:
            definition = t.definitions[0]

        results.append({
            "term_id": t.id,
            "term": t.term,
            "domain": t.domain or "—",
            "definition_preview": (
                (definition.definition[:200] + "…")
                if definition and len(definition.definition) > 200
                else (definition.definition if definition else None)
            ),
            "definition_lang": definition.language if definition else None,
            "status": t.status,
        })

    return results
