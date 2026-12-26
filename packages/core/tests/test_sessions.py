"""Tests for packages.core.auth.sessions."""

import pytest
from packages.core.auth.sessions import SessionManager


@pytest.fixture
def manager():
    return SessionManager(cookie_name="test_session", max_age=3600)


class TestSessionManager:
    def test_create_returns_token(self, manager):
        token = manager.create(user_id=42)
        assert isinstance(token, str)
        assert len(token) > 20

    def test_get_user_id_returns_correct_id(self, manager):
        token = manager.create(user_id=7)
        assert manager.get_user_id(token) == 7

    def test_get_user_id_returns_none_for_unknown_token(self, manager):
        assert manager.get_user_id("nonexistent_token") is None

    def test_destroy_invalidates_token(self, manager):
        token = manager.create(user_id=1)
        assert manager.get_user_id(token) == 1
        manager.destroy(token)
        assert manager.get_user_id(token) is None

    def test_destroy_unknown_token_does_not_raise(self, manager):
        manager.destroy("does_not_exist")  # Should not raise

    def test_multiple_sessions_independent(self, manager):
        t1 = manager.create(user_id=10)
        t2 = manager.create(user_id=20)
        assert manager.get_user_id(t1) == 10
        assert manager.get_user_id(t2) == 20
        manager.destroy(t1)
        assert manager.get_user_id(t1) is None
        assert manager.get_user_id(t2) == 20  # Still valid

    def test_unique_tokens(self, manager):
        tokens = {manager.create(user_id=1) for _ in range(100)}
        assert len(tokens) == 100  # All unique
