"""
Comment and collaboration service.
"""
from core.timeutil import utcnow

from sqlalchemy.orm import Session

from ..models import GlossaryTerm, GlossaryComment, GlossaryNotification


def add_comment(
    db: Session,
    term: GlossaryTerm,
    *,
    author_id: int,
    author_name: str,
    comment_type: str = "comment",
    content: str,
    parent_comment_id: int = None,
    suggested_change: str = None,
) -> GlossaryComment:
    """Add a comment or suggestion to a term."""
    comment = GlossaryComment(
        term_id=term.id,
        author_id=author_id,
        comment_type=comment_type,
        content=content.strip(),
        parent_comment_id=parent_comment_id if parent_comment_id else None,
        suggested_change=suggested_change.strip() if suggested_change else None,
        suggestion_status="pending" if comment_type == "suggestion" else None,
    )
    db.add(comment)

    # Notify term owner
    if term.owner_id and term.owner_id != author_id:
        db.add(GlossaryNotification(
            tenant_id=term.tenant_id,
            user_id=term.owner_id,
            term_id=term.id,
            notification_type="comment_added",
            title=f"New {comment_type} on: {term.term}",
            message=f"{author_name}: {content[:100]}...",
        ))

    return comment


def resolve_comment(
    db: Session,
    comment: GlossaryComment,
    resolved_by: int,
    accept: bool = False,
) -> None:
    """Resolve a comment or suggestion."""
    comment.resolved_at = utcnow()
    comment.resolved_by = resolved_by

    if comment.comment_type == "suggestion":
        comment.suggestion_status = "accepted" if accept else "rejected"
