"""
History and version control service.
"""
from core.timeutil import utcnow

import json
from core.ai_json import safe_json_field
from typing import List, Dict, Any

from sqlalchemy.orm import Session

from ..models import GlossaryTerm, GlossaryDefinition, GlossaryHistory


def create_history_entry(
    db: Session,
    term: GlossaryTerm,
    action: str,
    changed_by: int,
    field: str = None,
    old_val: str = None,
    new_val: str = None,
    snapshot: bool = True,
) -> GlossaryHistory:
    """Create a history entry, optionally with a full snapshot."""
    entry = GlossaryHistory(
        term_id=term.id,
        action=action,
        changed_by=changed_by,
        field_changed=field,
        old_value=old_val,
        new_value=new_val,
    )
    if snapshot:
        snap = {
            "term": term.term,
            "term_type": term.term_type,
            "abbreviation": term.abbreviation,
            "domain": term.domain,
            "status": term.status,
            "tags": term.tags,
            "definitions": [
                {
                    "language": d.language,
                    "definition": d.definition,
                    
                    
                }
                for d in term.definitions
            ],
        }
        entry.snapshot = json.dumps(snap)
    db.add(entry)
    return entry


def get_term_history(
    db: Session,
    term_id: int,
    user_resolver=None,
) -> List[Dict[str, Any]]:
    """
    Get history entries for a term.
    user_resolver: optional callable(user_id) -> User for resolving changer names.
    """
    entries = db.query(GlossaryHistory).filter(
        GlossaryHistory.term_id == term_id
    ).order_by(GlossaryHistory.changed_at.desc()).all()

    result = []
    for h in entries:
        changer = user_resolver(h.changed_by) if user_resolver else None
        snapshot = safe_json_field(h.snapshot, default=None)
        result.append({
            "entry": h,
            "changer": changer,
            "snapshot": snapshot,
        })
    return result


def restore_version(
    db: Session,
    term: GlossaryTerm,
    history_entry: GlossaryHistory,
    restored_by: int,
) -> None:
    """
    Restore a term to the state captured in a history snapshot.
    Raises ValueError if no snapshot available.
    """
    if not history_entry.snapshot:
        raise ValueError("No snapshot available for this version")

    if history_entry.term_id != term.id:
        raise ValueError("History entry does not belong to this term")

    snapshot = safe_json_field(history_entry.snapshot, default=None)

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
        existing_def = next(
            (d for d in term.definitions if d.language == def_data["language"]),
            None,
        )
        if existing_def:
            existing_def.definition = def_data["definition"]
            
            
            existing_def.updated_by = restored_by
            existing_def.updated_at = utcnow()
        else:
            new_def = GlossaryDefinition(
                term_id=term.id,
                language=def_data["language"],
                definition=def_data["definition"],
                
                
                updated_by=restored_by,
            )
            db.add(new_def)

    # Record the restore action
    restore_record = GlossaryHistory(
        term_id=term.id,
        action="restored",
        changed_by=restored_by,
        field_changed="all",
        old_value="version before restore",
        new_value=f"restored to version from {history_entry.changed_at}",
        parent_history_id=history_entry.id,
    )
    db.add(restore_record)
