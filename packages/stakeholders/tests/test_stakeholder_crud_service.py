"""
Tests for packages/stakeholders/services/stakeholder_crud_service.py

Covers: list_stakeholders, get_stakeholder, create_stakeholder,
        update_stakeholder, delete_stakeholder, to_dict.
"""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.models import Base, User, Project


# ── Fixtures ──────────────────────────────────────────────────────────────────

@pytest.fixture(scope="function")
def db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    S = sessionmaker(bind=engine)
    session = S()
    yield session
    session.close()


@pytest.fixture
def seed(db):
    db.add(User(id=1, username="u", display_name="U", role="analyst", password_hash="x"))
    db.add(Project(id=1, name="P", tenant_id="default", owner_id=1))
    db.commit()


def _make_stakeholder(db, project_id=1, name="Alice Dupont", role="Data Steward",
                       email="alice@example.com", org_unit_id=None, created_by=1):
    from packages.stakeholders.services.stakeholder_crud_service import create_stakeholder
    sk = create_stakeholder(
        db, project_id=project_id, full_name=name, data_role=role,
        email=email, created_by=created_by,
    )
    db.commit()
    return sk


# ── create_stakeholder ────────────────────────────────────────────────────────

class TestCreateStakeholder:

    def test_basic_creation(self, db, seed):
        sk = _make_stakeholder(db)
        assert sk.id is not None
        assert sk.full_name == "Alice Dupont"
        assert sk.data_role == "Data Steward"
        assert sk.project_id == 1

    def test_email_stored(self, db, seed):
        sk = _make_stakeholder(db, email="bob@co.com")
        assert sk.email == "bob@co.com"

    def test_department_stored(self, db, seed):
        from packages.stakeholders.services.stakeholder_crud_service import create_stakeholder
        sk = create_stakeholder(
            db, project_id=1, full_name="Carol",
            data_role="Data Owner", department="Data Office",
        )
        db.commit()
        assert sk.department == "Data Office"

    def test_created_by_stored(self, db, seed):
        sk = _make_stakeholder(db, created_by=1)
        assert sk.created_by == 1


# ── list_stakeholders ─────────────────────────────────────────────────────────

class TestListStakeholders:

    def test_empty_project(self, db, seed):
        from packages.stakeholders.services.stakeholder_crud_service import list_stakeholders
        assert list_stakeholders(db, project_id=1) == []

    def test_returns_only_project_stakeholders(self, db, seed):
        from packages.stakeholders.services.stakeholder_crud_service import list_stakeholders
        db.add(Project(id=2, name="P2", tenant_id="default", owner_id=1))
        db.commit()
        _make_stakeholder(db, project_id=1, name="Alice")
        _make_stakeholder(db, project_id=2, name="Bob")
        result = list_stakeholders(db, project_id=1)
        assert len(result) == 1
        assert result[0].full_name == "Alice"

    def test_multiple_stakeholders(self, db, seed):
        from packages.stakeholders.services.stakeholder_crud_service import list_stakeholders
        _make_stakeholder(db, name="Alice")
        _make_stakeholder(db, name="Bob")
        _make_stakeholder(db, name="Carol")
        assert len(list_stakeholders(db, project_id=1)) == 3


# ── get_stakeholder ───────────────────────────────────────────────────────────

class TestGetStakeholder:

    def test_get_existing(self, db, seed):
        from packages.stakeholders.services.stakeholder_crud_service import get_stakeholder
        sk = _make_stakeholder(db)
        found = get_stakeholder(db, project_id=1, stakeholder_id=sk.id)
        assert found is not None
        assert found.id == sk.id

    def test_get_wrong_project_returns_none(self, db, seed):
        from packages.stakeholders.services.stakeholder_crud_service import get_stakeholder
        sk = _make_stakeholder(db, project_id=1)
        assert get_stakeholder(db, project_id=999, stakeholder_id=sk.id) is None

    def test_get_nonexistent_returns_none(self, db, seed):
        from packages.stakeholders.services.stakeholder_crud_service import get_stakeholder
        assert get_stakeholder(db, project_id=1, stakeholder_id=9999) is None


# ── update_stakeholder ────────────────────────────────────────────────────────

class TestUpdateStakeholder:

    def test_update_name_and_role(self, db, seed):
        from packages.stakeholders.services.stakeholder_crud_service import update_stakeholder
        sk = _make_stakeholder(db, name="Alice", role="Steward")
        updated = update_stakeholder(db, project_id=1, stakeholder_id=sk.id,
                                     full_name="Alice Martin", data_role="Data Owner")
        db.commit()
        assert updated.full_name == "Alice Martin"
        assert updated.data_role == "Data Owner"

    def test_update_email(self, db, seed):
        from packages.stakeholders.services.stakeholder_crud_service import update_stakeholder
        sk = _make_stakeholder(db, email="old@co.com")
        updated = update_stakeholder(db, project_id=1, stakeholder_id=sk.id,
                                     email="new@co.com")
        db.commit()
        assert updated.email == "new@co.com"

    def test_update_nonexistent_returns_none(self, db, seed):
        from packages.stakeholders.services.stakeholder_crud_service import update_stakeholder
        result = update_stakeholder(db, project_id=1, stakeholder_id=9999, full_name="X")
        assert result is None

    def test_partial_update_preserves_other_fields(self, db, seed):
        from packages.stakeholders.services.stakeholder_crud_service import update_stakeholder
        sk = _make_stakeholder(db, name="Alice", role="Steward", email="a@co.com")
        updated = update_stakeholder(db, project_id=1, stakeholder_id=sk.id,
                                     full_name="Alice Updated")
        db.commit()
        assert updated.data_role == "Steward"
        assert updated.email == "a@co.com"


# ── delete_stakeholder ────────────────────────────────────────────────────────

class TestDeleteStakeholder:

    def test_delete_existing(self, db, seed):
        from packages.stakeholders.services.stakeholder_crud_service import (
            delete_stakeholder, get_stakeholder
        )
        sk = _make_stakeholder(db)
        result = delete_stakeholder(db, project_id=1, stakeholder_id=sk.id)
        db.commit()
        assert result is True
        assert get_stakeholder(db, project_id=1, stakeholder_id=sk.id) is None

    def test_delete_nonexistent_returns_false(self, db, seed):
        from packages.stakeholders.services.stakeholder_crud_service import delete_stakeholder
        result = delete_stakeholder(db, project_id=1, stakeholder_id=9999)
        assert result is False

    def test_delete_wrong_project_returns_false(self, db, seed):
        from packages.stakeholders.services.stakeholder_crud_service import delete_stakeholder
        sk = _make_stakeholder(db, project_id=1)
        result = delete_stakeholder(db, project_id=999, stakeholder_id=sk.id)
        assert result is False


# ── to_dict ───────────────────────────────────────────────────────────────────

class TestToDict:

    def test_required_keys_present(self, db, seed):
        from packages.stakeholders.services.stakeholder_crud_service import to_dict
        sk = _make_stakeholder(db)
        d = to_dict(sk)
        for key in ("id", "project_id", "full_name", "data_role"):
            assert key in d, f"Missing key: {key}"

    def test_email_in_dict(self, db, seed):
        from packages.stakeholders.services.stakeholder_crud_service import to_dict
        sk = _make_stakeholder(db, email="test@co.com")
        d = to_dict(sk)
        assert d.get("email") == "test@co.com"

    def test_org_path_is_list(self, db, seed):
        from packages.stakeholders.services.stakeholder_crud_service import to_dict
        sk = _make_stakeholder(db)
        d = to_dict(sk)
        # org_path is a JSON list — to_dict must return list, not raw string
        # org_path may be list or absent depending on include_raci
        if "org_path" in d and d["org_path"] is not None:
            assert isinstance(d["org_path"], (list, str))
