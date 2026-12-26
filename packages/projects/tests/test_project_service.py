"""Tests for project_service."""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from core.models import Base, User

from packages.projects.services import project_service


TENANT = "test-tenant"


@pytest.fixture(scope="module")
def engine():
    e = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(e)
    return e


@pytest.fixture
def db(engine):
    Session = sessionmaker(bind=engine)
    session = Session()
    yield session
    session.rollback()
    session.close()


@pytest.fixture(autouse=True)
def seed_user(db):
    """Create a test user for FK constraints."""
    from packages.core.auth.passwords import hash_password
    if not db.query(User).first():
        db.add(User(
            username="admin", display_name="Admin",
            role="admin", password_hash=hash_password("pass"), active=True,
        ))
        db.commit()


class TestCreateProject:
    def test_basic(self, db):
        p = project_service.create_project(
            db, tenant_id=TENANT, name="Test Project",
            client="Acme", owner_id=1, activate_l2=False,
        )
        db.commit()
        assert p.id is not None
        assert p.name == "Test Project"
        assert p.client == "Acme"
        assert p.tenant_id == TENANT
        assert p.archived is False

    def test_strips_whitespace(self, db):
        p = project_service.create_project(
            db, tenant_id=TENANT, name="  Spaces  ",
            client="  Client  ", activate_l2=False,
        )
        assert p.name == "Spaces"
        assert p.client == "Client"


class TestGetProject:
    def test_found(self, db):
        p = project_service.create_project(
            db, tenant_id=TENANT, name="Findme", activate_l2=False,
        )
        db.commit()
        found = project_service.get_project(db, p.id, tenant_id=TENANT)
        assert found is not None
        assert found.name == "Findme"

    def test_wrong_tenant(self, db):
        p = project_service.create_project(
            db, tenant_id=TENANT, name="Isolated", activate_l2=False,
        )
        db.commit()
        assert project_service.get_project(db, p.id, tenant_id="other") is None

    def test_not_found(self, db):
        assert project_service.get_project(db, 99999) is None


class TestListProjects:
    def test_active_only(self, db):
        p1 = project_service.create_project(
            db, tenant_id=TENANT, name="Active1", activate_l2=False,
        )
        p2 = project_service.create_project(
            db, tenant_id=TENANT, name="Archived1", activate_l2=False,
        )
        p2.archived = True
        db.commit()

        active, archived = project_service.list_projects(db, TENANT)
        active_names = [p.name for p in active]
        assert "Active1" in active_names
        assert "Archived1" not in active_names
        assert len(archived) == 0  # not requested

    def test_include_archived(self, db):
        active, archived = project_service.list_projects(db, TENANT, include_archived=True)
        archived_names = [p.name for p in archived]
        assert any("Archived" in n for n in archived_names)


class TestUpdateProject:
    def test_tracks_changes(self, db):
        p = project_service.create_project(
            db, tenant_id=TENANT, name="Original", client="Old", activate_l2=False,
        )
        db.commit()
        changes = project_service.update_project(
            db, p, updates={"name": "Updated", "client": "New"}
        )
        assert len(changes) == 2
        assert p.name == "Updated"
        assert p.client == "New"

    def test_no_change(self, db):
        p = project_service.create_project(
            db, tenant_id=TENANT, name="Same", activate_l2=False,
        )
        db.commit()
        changes = project_service.update_project(db, p, updates={"name": "Same"})
        assert len(changes) == 0


class TestArchiveProject:
    def test_toggle(self, db):
        p = project_service.create_project(
            db, tenant_id=TENANT, name="Toggle", activate_l2=False,
        )
        db.commit()
        assert p.archived is False
        result = project_service.archive_project(db, p)
        assert result is True
        assert p.archived is True
        result = project_service.archive_project(db, p)
        assert result is False
        assert p.archived is False


class TestDeleteProject:
    def test_delete(self, db):
        p = project_service.create_project(
            db, tenant_id=TENANT, name="ToDelete", activate_l2=False,
        )
        db.commit()
        pid = p.id
        project_service.delete_project(db, p)
        db.commit()
        assert project_service.get_project(db, pid) is None


class TestProjectStats:
    def test_empty_project(self, db):
        p = project_service.create_project(
            db, tenant_id=TENANT, name="Empty", activate_l2=False,
        )
        db.commit()
        stats = project_service.get_project_stats(db, p.id)
        assert stats["dom_count"] == 0
        assert stats["edge_count"] == 0
        for level in ("business_target", "critical_capability", "business_process", "realization"):
            assert stats["counts"][level] == 0
        # All matrices should be 0%
        for mkey, ms in stats["matrix_stats"].items():
            assert ms["pct"] == 0
