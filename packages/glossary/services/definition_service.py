"""
Multilingual definition service.
"""
from core.timeutil import utcnow

from sqlalchemy.orm import Session

from ..models import GlossaryTerm, GlossaryDefinition


def add_definition(
    db: Session,
    term: GlossaryTerm,
    *,
    language: str,
    definition: str,
    example: str = None,
    source: str = None,
    updated_by: int,
) -> GlossaryDefinition:
    """Add a new definition in a given language. Raises ValueError if already exists."""
    existing = next((d for d in term.definitions if d.language == language), None)
    if existing:
        raise ValueError(f"Definition already exists for {language.upper()}")

    new_def = GlossaryDefinition(
        term_id=term.id,
        language=language,
        definition=definition.strip(),
        example=example.strip() if example else None,
        source=source.strip() if source else None,
        updated_by=updated_by,
    )
    db.add(new_def)
    term.updated_at = utcnow()
    return new_def


def update_definition(
    db: Session,
    definition: GlossaryDefinition,
    *,
    text: str = None,
    example: str = None,
    source: str = None,
    updated_by: int,
) -> None:
    """Update an existing definition."""
    if text is not None:
        definition.definition = text.strip()
    if example is not None:
        definition.example = example.strip() or None
    if source is not None:
        definition.source = source.strip() or None
    definition.updated_by = updated_by
    definition.updated_at = utcnow()
