"""
User profile preferences and password management service.

All functions are pure: take a Session, return data. No HTTP concerns.
Extracted from api/routes/auth.py profile routes.
"""

from typing import Dict, Any, List, Tuple

from sqlalchemy.orm import Session

from core.models import User
from core.auth import hash_password, verify_password

# Valid choices for user preferences
VALID_LANGUAGES = ("en", "fr", "nl", "de", "es", "it", "pt")
VALID_THEMES = ("dark", "light")


def get_profile(user: User) -> Dict[str, Any]:
    """
    Return profile data for the current user.

    Pure transform — no database queries needed beyond the user object.
    """
    return {
        "id": user.id,
        "username": user.username,
        "display_name": user.display_name,
        "role": user.role,
        "theme": user.theme or "dark",
        "default_language": user.default_language or "en",
        "active": user.active,
        "created_at": user.created_at.isoformat() if user.created_at else None,
    }


def update_profile(
    db: Session,
    *,
    user: User,
    display_name: str = None,
    default_language: str = None,
    theme: str = None,
) -> List[Tuple[str, str, str]]:
    """
    Update user profile settings. Returns list of (field, old_value, new_value) changes.

    Only updates fields that are provided and different from current values.
    """
    changes: List[Tuple[str, str, str]] = []

    if display_name is not None:
        clean_name = display_name.strip()
        if clean_name and clean_name != user.display_name:
            changes.append(("display_name", user.display_name, clean_name))
            user.display_name = clean_name

    if default_language is not None:
        lang = default_language if default_language in VALID_LANGUAGES else "en"
        old_lang = user.default_language or "en"
        if lang != old_lang:
            changes.append(("default_language", old_lang, lang))
            user.default_language = lang

    if theme is not None:
        t = theme if theme in VALID_THEMES else "dark"
        old_theme = user.theme or "dark"
        if t != old_theme:
            changes.append(("theme", old_theme, t))
            user.theme = t

    if changes:
        db.flush()

    return changes


def update_theme(
    db: Session,
    *,
    user: User,
    theme: str,
) -> str:
    """
    Update only the user's theme. Returns the applied theme value.

    Convenience function for the theme toggle endpoint.
    """
    t = theme if theme in VALID_THEMES else "dark"
    user.theme = t
    db.flush()
    return t


def change_password(
    db: Session,
    *,
    user: User,
    current_password: str,
    new_password: str,
) -> Dict[str, Any]:
    """
    Change the user's password after verifying the current one.

    Returns:
        {"ok": True} on success
        {"ok": False, "error": "wrong_password"} if current password is wrong
        {"ok": False, "error": "too_short"} if the new password is shorter than MIN_PASSWORD_LENGTH,
        identical to the current one or the built-in default (same policy as the profile page)
    """
    from core.auth import BUILTIN_ADMIN_PASSWORD, MIN_PASSWORD_LENGTH
    if not verify_password(current_password, user.password_hash):
        return {"ok": False, "error": "wrong_password"}

    if (len(new_password) < MIN_PASSWORD_LENGTH or new_password == current_password
            or new_password == BUILTIN_ADMIN_PASSWORD):
        return {"ok": False, "error": "too_short"}

    user.password_hash = hash_password(new_password)
    user.must_change_password = False
    db.flush()
    return {"ok": True}
