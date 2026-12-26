"""
Audit logging service for STRADA.

All mutations across all modules must be logged through this service.
The logger is framework-agnostic — it takes a SQLAlchemy session and
an ORM class, not FastAPI-specific objects.

Usage:
    from packages.core.audit import log_action

    log_action(
        db=session,
        audit_class=AuditLog,
        user_id=current_user.id,
        action="created",
        description="Created project 'Alpha'",
        entity_type="project",
        entity_id="42",
        project_id=42,
    )
"""
from core.timeutil import utcnow

from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

from sqlalchemy.orm import Session


@dataclass
class AuditEntry:
    """Structured audit event data. Passed to log_action for recording."""

    user_id: int
    action: str
    description: str
    entity_type: Optional[str] = None
    entity_id: Optional[str] = None
    project_id: Optional[int] = None
    timestamp: Optional[datetime] = field(default_factory=utcnow)


def log_action(
    db: Session,
    audit_class,
    user_id: int,
    action: str,
    description: str,
    entity_type: Optional[str] = None,
    entity_id: Optional[str] = None,
    project_id: Optional[int] = None,
) -> None:
    """
    Write an immutable audit log entry.

    This function adds the entry to the session but does NOT commit.
    The caller is responsible for committing the transaction, ensuring
    the audit record and the business operation are atomic.

    Args:
        db: SQLAlchemy session (active transaction).
        audit_class: The ORM AuditLog class (avoids circular model imports).
        user_id: ID of the user performing the action.
        action: Verb describing the action (created, updated, deleted, etc.).
        description: Human-readable description of what happened.
        entity_type: Type of entity affected (project, node, user, etc.).
        entity_id: ID of the affected entity (as string).
        project_id: Associated project ID, if applicable.
    """
    entry = audit_class(
        user_id=user_id,
        timestamp=utcnow(),
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        project_id=project_id,
        description=description,
    )
    db.add(entry)
