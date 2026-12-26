"""Tests for system_service."""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.models import Base, User
from packages.settings.services import system_service


@pytest.fixture
def db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()

    # Seed a user
    user = User(id=1, username="admin", display_name="Admin", role="admin",
                password_hash="test_hash", active=True)
    session.add(user)
    session.commit()

    yield session
    session.close()


class TestModuleRegistry:
    def test_returns_all_modules(self):
        registry = system_service.get_module_registry()
        assert "glossary" in registry
        assert "projects" in registry
        assert "matrices" in registry
        assert "settings" in registry

    def test_module_has_required_fields(self):
        registry = system_service.get_module_registry()
        for key, mod in registry.items():
            assert "label" in mod, f"{key} missing 'label'"
            assert "icon" in mod, f"{key} missing 'icon'"
            assert "desc" in mod, f"{key} missing 'desc'"
            assert "endpoints" in mod, f"{key} missing 'endpoints'"
            assert isinstance(mod["endpoints"], int), f"{key} endpoints should be int"

    def test_get_module_info(self):
        info = system_service.get_module_info("glossary")
        assert info is not None
        assert info["label"] == "Glossary"

    def test_get_module_info_missing(self):
        info = system_service.get_module_info("nonexistent")
        assert info is None

    def test_total_endpoints(self):
        total = system_service.get_total_endpoints()
        assert total > 0
        # Verify it matches sum of individual modules
        registry = system_service.get_module_registry()
        expected = sum(m["endpoints"] for m in registry.values())
        assert total == expected


class TestSystemInfo:
    def test_returns_expected_keys(self, db):
        info = system_service.get_system_info(db)
        expected_keys = {"version", "python", "os", "projects", "users", "audit_entries",
                         "total_endpoints", "module_count"}
        assert expected_keys.issubset(set(info.keys()))

    def test_counts_active_users(self, db):
        info = system_service.get_system_info(db)
        assert info["users"] == 1  # Seeded admin user


class TestAboutInfo:
    def test_returns_expected_keys(self):
        info = system_service.get_about_info()
        assert "app_name" in info
        assert info["app_name"] == "STRADA"
        assert "description" in info
        assert "highlights" in info
        assert isinstance(info["highlights"], list)
        assert len(info["highlights"]) > 0
        assert "author" in info
        assert info["author"] == "Pascal Laveaux"
