"""Tests for profile_service."""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.models import Base, User
from core.auth import hash_password
from packages.settings.services import profile_service


@pytest.fixture
def db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()

    # Seed a user with known password
    user = User(
        id=1, username="testuser", display_name="Test User",
        role="analyst", password_hash=hash_password("secret123"),
        active=True, theme="dark", default_language="en",
    )
    session.add(user)
    session.commit()

    yield session
    session.close()


def _get_user(db) -> User:
    return db.query(User).get(1)


class TestGetProfile:
    def test_returns_profile_data(self, db):
        user = _get_user(db)
        profile = profile_service.get_profile(user)

        assert profile["id"] == 1
        assert profile["username"] == "testuser"
        assert profile["display_name"] == "Test User"
        assert profile["role"] == "analyst"
        assert profile["theme"] == "dark"
        assert profile["default_language"] == "en"
        assert profile["active"] is True


class TestUpdateProfile:
    def test_updates_display_name(self, db):
        user = _get_user(db)
        changes = profile_service.update_profile(db, user=user, display_name="New Name")
        db.commit()

        assert len(changes) == 1
        assert changes[0] == ("display_name", "Test User", "New Name")
        assert user.display_name == "New Name"

    def test_updates_language(self, db):
        user = _get_user(db)
        changes = profile_service.update_profile(db, user=user, default_language="fr")
        db.commit()

        assert len(changes) == 1
        assert changes[0][0] == "default_language"
        assert user.default_language == "fr"

    def test_updates_theme(self, db):
        user = _get_user(db)
        changes = profile_service.update_profile(db, user=user, theme="light")
        db.commit()

        assert len(changes) == 1
        assert changes[0] == ("theme", "dark", "light")
        assert user.theme == "light"

    def test_ignores_invalid_language(self, db):
        user = _get_user(db)
        changes = profile_service.update_profile(db, user=user, default_language="xx")
        db.commit()

        # Should fall back to "en", same as current — no change
        assert len(changes) == 0
        assert user.default_language == "en"

    def test_ignores_invalid_theme(self, db):
        user = _get_user(db)
        changes = profile_service.update_profile(db, user=user, theme="neon")
        db.commit()

        # Should fall back to "dark", same as current — no change
        assert len(changes) == 0
        assert user.theme == "dark"

    def test_multiple_changes_at_once(self, db):
        user = _get_user(db)
        changes = profile_service.update_profile(
            db, user=user,
            display_name="Pascal",
            default_language="nl",
            theme="light",
        )
        db.commit()

        assert len(changes) == 3

    def test_no_changes_when_same_values(self, db):
        user = _get_user(db)
        changes = profile_service.update_profile(
            db, user=user,
            display_name="Test User",
            default_language="en",
            theme="dark",
        )
        assert len(changes) == 0


class TestUpdateTheme:
    def test_sets_valid_theme(self, db):
        user = _get_user(db)
        result = profile_service.update_theme(db, user=user, theme="light")
        db.commit()

        assert result == "light"
        assert user.theme == "light"

    def test_falls_back_to_dark_for_invalid(self, db):
        user = _get_user(db)
        result = profile_service.update_theme(db, user=user, theme="invalid")
        db.commit()

        assert result == "dark"


class TestChangePassword:
    def test_successful_change(self, db):
        user = _get_user(db)
        result = profile_service.change_password(
            db, user=user, current_password="secret123", new_password="newsecret456",
        )
        db.commit()

        assert result["ok"] is True

    def test_wrong_current_password(self, db):
        user = _get_user(db)
        result = profile_service.change_password(
            db, user=user, current_password="wrongpassword", new_password="newsecret456",
        )

        assert result["ok"] is False
        assert result["error"] == "wrong_password"

    def test_new_password_too_short(self, db):
        user = _get_user(db)
        result = profile_service.change_password(
            db, user=user, current_password="secret123", new_password="abc",
        )

        assert result["ok"] is False
        assert result["error"] == "too_short"
