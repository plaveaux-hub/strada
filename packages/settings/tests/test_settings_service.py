"""Tests for settings_service."""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.models import Base, User
from packages.settings.services import settings_service


@pytest.fixture
def db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()

    # Seed a user
    user = User(id=1, username="admin", display_name="Admin", role="admin", password_hash="test_hash")
    session.add(user)
    session.commit()

    yield session
    session.close()


TENANT = "test-tenant"


class TestGetSetting:
    def test_returns_default_when_not_found(self, db):
        result = settings_service.get_setting(db, tenant_id=TENANT, key="missing", default="fallback")
        assert result == "fallback"

    def test_returns_value_when_found(self, db):
        settings_service.set_setting(db, tenant_id=TENANT, key="my_key", value="my_value", updated_by=1)
        db.commit()

        result = settings_service.get_setting(db, tenant_id=TENANT, key="my_key")
        assert result == "my_value"

    def test_tenant_isolation(self, db):
        settings_service.set_setting(db, tenant_id="tenant-a", key="shared_key", value="value-a", updated_by=1)
        settings_service.set_setting(db, tenant_id="tenant-b", key="shared_key", value="value-b", updated_by=1)
        db.commit()

        assert settings_service.get_setting(db, tenant_id="tenant-a", key="shared_key") == "value-a"
        assert settings_service.get_setting(db, tenant_id="tenant-b", key="shared_key") == "value-b"


class TestSetSetting:
    def test_creates_new_setting(self, db):
        setting = settings_service.set_setting(
            db, tenant_id=TENANT, key="new_key", value="new_value", updated_by=1,
        )
        db.commit()

        assert setting.key == "new_key"
        assert setting.value == "new_value"
        assert setting.tenant_id == TENANT
        assert setting.updated_by == 1

    def test_updates_existing_setting(self, db):
        settings_service.set_setting(db, tenant_id=TENANT, key="update_me", value="old", updated_by=1)
        db.commit()

        settings_service.set_setting(db, tenant_id=TENANT, key="update_me", value="new", updated_by=1)
        db.commit()

        result = settings_service.get_setting(db, tenant_id=TENANT, key="update_me")
        assert result == "new"

    def test_sets_category(self, db):
        setting = settings_service.set_setting(
            db, tenant_id=TENANT, key="api_key", value="sk-123",
            category="integration", updated_by=1,
        )
        db.commit()
        assert setting.category == "integration"

    def test_sets_description(self, db):
        setting = settings_service.set_setting(
            db, tenant_id=TENANT, key="api_key", value="sk-123",
            description="Anthropic API key for AI features", updated_by=1,
        )
        db.commit()
        assert setting.description == "Anthropic API key for AI features"


class TestDeleteSetting:
    def test_deletes_existing(self, db):
        settings_service.set_setting(db, tenant_id=TENANT, key="to_delete", value="bye", updated_by=1)
        db.commit()

        result = settings_service.delete_setting(db, tenant_id=TENANT, key="to_delete")
        db.commit()
        assert result is True
        assert settings_service.get_setting(db, tenant_id=TENANT, key="to_delete", default="gone") == "gone"

    def test_returns_false_for_missing(self, db):
        result = settings_service.delete_setting(db, tenant_id=TENANT, key="nonexistent")
        assert result is False


class TestListSettings:
    def test_lists_all_settings(self, db):
        settings_service.set_setting(db, tenant_id=TENANT, key="a", value="1", updated_by=1)
        settings_service.set_setting(db, tenant_id=TENANT, key="b", value="2", updated_by=1)
        db.commit()

        items = settings_service.list_settings(db, tenant_id=TENANT)
        assert len(items) == 2
        keys = [s["key"] for s in items]
        assert "a" in keys
        assert "b" in keys

    def test_filters_by_category(self, db):
        settings_service.set_setting(db, tenant_id=TENANT, key="x", value="1", category="general", updated_by=1)
        settings_service.set_setting(db, tenant_id=TENANT, key="y", value="2", category="integration", updated_by=1)
        db.commit()

        items = settings_service.list_settings(db, tenant_id=TENANT, category="integration")
        assert len(items) == 1
        assert items[0]["key"] == "y"

    def test_masks_secrets(self, db):
        settings_service.set_setting(
            db, tenant_id=TENANT, key="anthropic_api_key", value="sk-ant-api03-abcdef1234567890",
            updated_by=1,
        )
        db.commit()

        items = settings_service.list_settings(db, tenant_id=TENANT, mask_secrets=True)
        api_setting = next(s for s in items if s["key"] == "anthropic_api_key")
        assert "•" in api_setting["value"]
        assert not api_setting["value"].endswith("1234567890")


class TestIsApiKeyConfigured:
    def test_not_configured(self, db):
        result = settings_service.is_api_key_configured(db, tenant_id=TENANT)
        assert result["configured"] is False
        assert result["masked"] == ""

    def test_configured(self, db):
        settings_service.set_setting(
            db, tenant_id=TENANT, key="anthropic_api_key", value="sk-ant-api03-abcdefghijklmnop",
            updated_by=1,
        )
        db.commit()

        result = settings_service.is_api_key_configured(db, tenant_id=TENANT)
        assert result["configured"] is True
        assert result["masked"].startswith("sk-ant-a")
        assert "•" in result["masked"]
