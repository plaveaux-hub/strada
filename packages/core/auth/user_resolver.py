"""
User resolution from HTTP request.

Pure function that takes a request + db session and returns the authenticated
User, or None. Decoupled from any specific ORM model import — the caller
provides the User class to query.
"""

from typing import Optional

from sqlalchemy.orm import Session

from packages.core.auth.sessions import get_session_manager


def resolve_current_user(request, db: Session, user_class) -> Optional[object]:
    """
    Resolve the currently authenticated user from the request cookie.

    Args:
        request: FastAPI/Starlette Request object.
        db: SQLAlchemy session.
        user_class: The ORM User class to query (avoids circular imports).

    Returns:
        The User object if authenticated and active, None otherwise.
    """
    manager = get_session_manager()
    token = manager.get_token_from_request(request)
    if not token:
        return None

    user_id = manager.get_user_id(token)
    if not user_id:
        return None

    user = db.get(user_class, user_id)
    if user and getattr(user, "active", True):
        return user

    return None
