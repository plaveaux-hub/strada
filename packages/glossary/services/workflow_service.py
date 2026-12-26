"""
Status workflow service — transitions, validation, notifications.
"""
from core.timeutil import utcnow

from typing import List
from sqlalchemy.orm import Session

from ..models import GlossaryTerm, GlossaryNotification


def submit_for_validation(
    db: Session,
    term: GlossaryTerm,
    submitted_by: int,
    submitter_name: str,
    admin_user_ids: List[int],
) -> None:
    """Submit a draft term for validation. Sends notifications."""
    if term.status != "draft":
        raise ValueError("Only draft terms can be submitted")

    # Notify owner
    if term.owner_id and term.owner_id != submitted_by:
        _notify(db, term, term.owner_id, "validation_requested",
                f"Validation requested for: {term.term}",
                f"{submitter_name} has submitted this term for validation.")

    # Notify admins
    for aid in admin_user_ids:
        if aid != submitted_by:
            _notify(db, term, aid, "validation_requested",
                    f"Validation requested for: {term.term}",
                    f"{submitter_name} has submitted this term for validation.")


def validate_term(
    db: Session,
    term: GlossaryTerm,
    validator_id: int,
    validator_name: str,
) -> str:
    """Validate a term. Returns old status."""
    old_status = term.status
    term.status = "validated"
    term.validator_id = validator_id
    term.validated_at = utcnow()

    if term.created_by and term.created_by != validator_id:
        _notify(db, term, term.created_by, "validation_complete",
                f"Term validated: {term.term}",
                f"{validator_name} has validated this term.")

    return old_status


def archive_term(db: Session, term: GlossaryTerm) -> str:
    """Archive a term. Returns old status."""
    old_status = term.status
    term.status = "archived"
    return old_status


def restore_status(db: Session, term: GlossaryTerm, target_status: str = "draft") -> str:
    """Restore a term from archived. Returns old status."""
    if target_status not in ("draft", "validated"):
        target_status = "draft"
    old_status = term.status
    term.status = target_status
    return old_status


def get_notifications(
    db: Session,
    tenant_id: str,
    user_id: int,
    unread_only: bool = True,
    limit: int = 10,
) -> list:
    """Get notifications for a user."""
    query = db.query(GlossaryNotification).filter(
        GlossaryNotification.tenant_id == tenant_id,
        GlossaryNotification.user_id == user_id,
    )
    if unread_only:
        query = query.filter(GlossaryNotification.read == False)
    return query.order_by(GlossaryNotification.created_at.desc()).limit(limit).all()


def mark_notification_read(db: Session, notification: GlossaryNotification) -> None:
    """Mark a notification as read."""
    notification.read = True
    notification.read_at = utcnow()


def mark_all_read(db: Session, tenant_id: str, user_id: int) -> int:
    """Mark all notifications as read. Returns count updated."""
    return db.query(GlossaryNotification).filter(
        GlossaryNotification.tenant_id == tenant_id,
        GlossaryNotification.user_id == user_id,
        GlossaryNotification.read == False,
    ).update({"read": True, "read_at": utcnow()})


def _notify(
    db: Session, term: GlossaryTerm, user_id: int,
    notif_type: str, title: str, message: str = None,
) -> None:
    """Internal: create a notification."""
    db.add(GlossaryNotification(
        tenant_id=term.tenant_id,
        user_id=user_id,
        term_id=term.id,
        notification_type=notif_type,
        title=title,
        message=message,
    ))
