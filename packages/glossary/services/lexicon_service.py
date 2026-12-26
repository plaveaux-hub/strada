"""
Lexicon service — backward-compatible lexicon API using glossary data.

Provides the JSON payload for client-side term highlighting.
Pure function: Session in, data out.
"""

from sqlalchemy.orm import Session
from core.models import GlossaryTerm


def get_lexicon(db: Session, *, tenant_id: str = "default") -> list:
    """
    Return glossary terms in lexicon format for client-side highlighting.
    """
    terms = (
        db.query(GlossaryTerm)
        .filter(
            GlossaryTerm.status != "archived",
            GlossaryTerm.principal_term_id == None,
            GlossaryTerm.tenant_id == tenant_id,
        )
        .order_by(GlossaryTerm.term)
        .all()
    )

    result = []
    for t in terms:
        definition = next((d for d in t.definitions if d.language == "en"), None)
        if not definition and t.definitions:
            definition = t.definitions[0]

        if t.term_type == "acronym":
            result.append({
                "id": t.id,
                "type": "acronym",
                "term": t.abbreviation or t.term,
                "definition": definition.definition if definition else "",
                "abbreviation": t.abbreviation or "",
                "full_form": t.term,
            })
        else:
            result.append({
                "id": t.id,
                "type": "vocabulary",
                "term": t.term,
                "definition": definition.definition if definition else "",
                "abbreviation": t.abbreviation or "",
                "full_form": "",
            })

    return result
