"""
Session management for STRADA.

Cookie-based sessions with an in-memory store. For SaaS deployment,
the store should be replaced with Redis or a database-backed session table.
"""

import secrets
from typing import Optional

from packages.core.config import get_config


class SessionManager:
    """
    Manages authentication sessions.

    Stores session tokens mapped to user IDs. Currently in-memory;
    the interface is designed to be backed by Redis or DB later.
    """

    def __init__(self, cookie_name: Optional[str] = None, max_age: Optional[int] = None):
        cfg = get_config()
        self.cookie_name = cookie_name or cfg.session_cookie_name
        self.max_age = max_age or cfg.session_max_age
        self._store: dict[str, int] = {}  # token → user_id

    def create(self, user_id: int) -> str:
        """Create a new session and return the token."""
        token = secrets.token_urlsafe(32)
        self._store[token] = user_id
        return token

    def get_user_id(self, token: str) -> Optional[int]:
        """Return the user_id for a token, or None if invalid/expired."""
        return self._store.get(token)

    def destroy(self, token: str) -> None:
        """Invalidate a session token."""
        self._store.pop(token, None)

    def set_cookie(self, response, token: str) -> None:
        """Set the session cookie on a FastAPI/Starlette response."""
        import os
        secure = os.environ.get("STRADA_INSECURE_COOKIES", "").lower() not in ("1", "true")
        response.set_cookie(
            self.cookie_name,
            token,
            httponly=True,
            samesite="strict",
            secure=secure,
            max_age=self.max_age,
        )

    def clear_cookie(self, response) -> None:
        """Remove the session cookie from a response."""
        response.delete_cookie(self.cookie_name)

    def get_token_from_request(self, request) -> Optional[str]:
        """Extract the session token from a request's cookies."""
        return request.cookies.get(self.cookie_name)


# ── Singleton ──

_manager: Optional[SessionManager] = None


def get_session_manager() -> SessionManager:
    """Return the global SessionManager singleton."""
    global _manager
    if _manager is None:
        _manager = SessionManager()
    return _manager


def reset_session_manager():
    """Reset the singleton (for tests)."""
    global _manager
    _manager = None
