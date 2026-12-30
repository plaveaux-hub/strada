"""
Lexicon service — the JSON payload for client-side term highlighting, from the glossary.
Pure function: Session in, data out.
"""
from typing import Optional

from sqlalchemy.orm import Session, selectinload

from core.models import GlossaryTerm

from .priority_service import for_tooltips, prioritise, project_terms


def get_lexicon(db: Session, *, tenant_id: str = "default", project_id: Optional[int] = None,
                framework: Optional[dict] = None) -> list:
    """Terms to highlight: those of the project's vocabularies, one entry per text (see priority_service)."""
    terms = (project_terms(db, project_id).options(selectinload(GlossaryTerm.definitions))
             .filter(GlossaryTerm.status != "archived", GlossaryTerm.tenant_id == tenant_id)
             .order_by(GlossaryTerm.term).all())
    result = []
    for token, e in for_tooltips(prioritise(db, terms, framework=framework)):
        acronym = e.term.term_type == "acronym"
        result.append({
            "id": e.term.id,
            "type": "acronym" if acronym else "vocabulary",
            "term": token,
            "definition": e.definition()[0],
            "abbreviation": e.term.abbreviation or "",
            "full_form": e.term.term if acronym else "",
        })
    return sorted(result, key=lambda r: r["term"])
