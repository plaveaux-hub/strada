"""
Tests for packages.projects.services.scope_service (GAP-03, v0.21)

Covers: scope resolution logic, grant/revoke CRUD, propose/approve/reject
        lifecycle, expiry mechanism, summary aggregation, backward compat.
"""

import pytest
from datetime import datetime, timedelta
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from unittest.mock import patch

import core.models  # noqa: F401 — registers every table: the file also runs alone
from packages.core.models.base import Base


# ── Fixtures ──────────────────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def engine():
    e = create_engine("sqlite:///:memory:", echo=False)
    Base.metadata.create_all(e)
    return e


@pytest.fixture
def db(engine):
    Session = sessionmaker(bind=engine)
    s = Session()
    yield s
    s.rollback()
    s.close()


@pytest.fixture
def user(db):
    from core.models import User
    from packages.core.auth.passwords import hash_password
    u = User(username=f"user_{id(db)}", display_name="U",
             password_hash=hash_password("p"), role="analyst")
    db.add(u); db.flush()
    return u


@pytest.fixture
def admin(db):
    from core.models import User
    from packages.core.auth.passwords import hash_password
    a = User(username=f"admin_{id(db)}", display_name="A",
             password_hash=hash_password("p"), role="admin")
    db.add(a); db.flush()
    return a


@pytest.fixture
def project(db):
    from core.models import Project
    p = Project(name="Scope Test", tenant_id="default")
    db.add(p); db.flush()
    return p


@pytest.fixture
def member(db, project, user):
    from core.models import ProjectMember
    m = ProjectMember(project_id=project.id, user_id=user.id, role="analyst")
    db.add(m); db.flush()
    return m


# ── Tests: resolve_member_access ──────────────────────────────────────────────

class TestResolveAccess:

    def test_non_member_returns_none(self, db, project, user):
        from packages.projects.services.scope_service import resolve_member_access
        result = resolve_member_access(
            db, project_id=project.id, user_id=9999,
        )
        assert result == "none"

    def test_member_without_scopes_returns_full(self, db, project, member, user):
        from packages.projects.services.scope_service import resolve_member_access
        result = resolve_member_access(
            db, project_id=project.id, user_id=user.id,
            dc_anchor_id="MANAGE.L2.4",
        )
        assert result == "full"

    def test_scoped_member_matching_anchor_returns_level(
            self, db, project, member, user, admin):
        from packages.projects.services.scope_service import (
            resolve_member_access, grant_scope,
        )
        grant_scope(db, project_id=project.id, user_id=user.id,
                    scope_type="dc_anchor", scope_value="MANAGE.L2.4",
                    access_level="propose", granted_by=admin.id)
        db.flush()
        result = resolve_member_access(
            db, project_id=project.id, user_id=user.id,
            dc_anchor_id="MANAGE.L2.4",
        )
        assert result == "propose"

    def test_scoped_member_unmatched_anchor_returns_view(
            self, db, project, member, user, admin):
        from packages.projects.services.scope_service import (
            resolve_member_access, grant_scope,
        )
        grant_scope(db, project_id=project.id, user_id=user.id,
                    scope_type="dc_anchor", scope_value="OTHER.L2.1",
                    access_level="edit", granted_by=admin.id)
        db.flush()
        result = resolve_member_access(
            db, project_id=project.id, user_id=user.id,
            dc_anchor_id="MANAGE.L2.4",   # different anchor
        )
        assert result == "view"

    def test_expired_scope_returns_view(self, db, project, member, user, admin):
        from packages.projects.services.scope_service import (
            resolve_member_access, grant_scope,
        )
        past = datetime.utcnow() - timedelta(days=1)
        grant_scope(db, project_id=project.id, user_id=user.id,
                    scope_type="dc_anchor", scope_value="EXPIRED.L2.1",
                    access_level="edit", granted_by=admin.id,
                    valid_until=past)
        db.flush()
        result = resolve_member_access(
            db, project_id=project.id, user_id=user.id,
            dc_anchor_id="EXPIRED.L2.1",
        )
        assert result == "view"

    def test_project_scope_matches_any_anchor(self, db, project, member, user, admin):
        from packages.projects.services.scope_service import (
            resolve_member_access, grant_scope,
        )
        grant_scope(db, project_id=project.id, user_id=user.id,
                    scope_type="project", scope_value=str(project.id),
                    access_level="propose", granted_by=admin.id)
        db.flush()
        result = resolve_member_access(
            db, project_id=project.id, user_id=user.id,
            dc_anchor_id="ANYTHING.L2.9",
        )
        assert result == "propose"


# ── Tests: can_edit / can_propose ─────────────────────────────────────────────

class TestHelpers:

    def test_can_edit_full_member(self, db, project, member, user):
        from packages.projects.services.scope_service import can_edit
        assert can_edit(db, project_id=project.id, user_id=user.id) is True

    def test_can_propose_propose_level(self, db, project, member, user, admin):
        from packages.projects.services.scope_service import can_propose, grant_scope
        grant_scope(db, project_id=project.id, user_id=user.id,
                    scope_type="dc_anchor", scope_value="TEST.L2.1",
                    access_level="propose", granted_by=admin.id)
        db.flush()
        assert can_propose(
            db, project_id=project.id, user_id=user.id,
            dc_anchor_id="TEST.L2.1",
        ) is True

    def test_cannot_edit_propose_level(self, db, project, member, user, admin):
        from packages.projects.services.scope_service import can_edit, grant_scope
        grant_scope(db, project_id=project.id, user_id=user.id,
                    scope_type="dc_anchor", scope_value="TEST.L2.2",
                    access_level="propose", granted_by=admin.id)
        db.flush()
        assert can_edit(
            db, project_id=project.id, user_id=user.id,
            dc_anchor_id="TEST.L2.2",
        ) is False


# ── Tests: grant / revoke / list ──────────────────────────────────────────────

class TestScopeCRUD:

    def test_grant_creates_scope(self, db, project, member, user, admin):
        from packages.projects.services.scope_service import grant_scope, list_member_scopes
        grant_scope(db, project_id=project.id, user_id=user.id,
                    scope_type="dc_anchor", scope_value="CRUD.L2.1",
                    access_level="edit", granted_by=admin.id)
        db.flush()
        scopes = list_member_scopes(db, project_id=project.id, user_id=user.id)
        assert any(s["scope_value"] == "CRUD.L2.1" for s in scopes)

    def test_grant_updates_existing_scope(self, db, project, member, user, admin):
        from packages.projects.services.scope_service import grant_scope, list_member_scopes
        grant_scope(db, project_id=project.id, user_id=user.id,
                    scope_type="dc_anchor", scope_value="CRUD.L2.2",
                    access_level="view", granted_by=admin.id)
        db.flush()
        # Update same scope
        grant_scope(db, project_id=project.id, user_id=user.id,
                    scope_type="dc_anchor", scope_value="CRUD.L2.2",
                    access_level="edit", granted_by=admin.id)
        db.flush()
        scopes = list_member_scopes(db, project_id=project.id, user_id=user.id)
        matching = [s for s in scopes if s["scope_value"] == "CRUD.L2.2"]
        assert len(matching) == 1
        assert matching[0]["access_level"] == "edit"

    def test_revoke_deletes_scope(self, db, project, member, user, admin):
        from packages.projects.services.scope_service import (
            grant_scope, revoke_scope, list_member_scopes,
        )
        s = grant_scope(db, project_id=project.id, user_id=user.id,
                        scope_type="dc_anchor", scope_value="CRUD.L2.3",
                        access_level="view", granted_by=admin.id)
        db.flush()
        deleted = revoke_scope(db, scope_id=s.id, project_id=project.id)
        db.flush()
        assert deleted is True
        scopes = list_member_scopes(db, project_id=project.id, user_id=user.id)
        assert not any(s2["scope_value"] == "CRUD.L2.3" for s2 in scopes)

    def test_invalid_access_level_raises(self, db, project, member, user, admin):
        from packages.projects.services.scope_service import grant_scope
        with pytest.raises(ValueError, match="Invalid access_level"):
            grant_scope(db, project_id=project.id, user_id=user.id,
                        scope_type="dc_anchor", scope_value="X",
                        access_level="superuser", granted_by=admin.id)


# ── Tests: PendingIndicatorUpdate lifecycle ───────────────────────────────────

class TestPendingLifecycle:

    def _mock_state_update(self):
        """Patch dc_dashboard state_service to avoid DB dependency."""
        return patch(
            "packages.dc_dashboard.services.state_service.update_dc_state",
            return_value={"id": 999},
        )

    def test_propose_creates_pending(self, db, project, user):
        from packages.projects.services.scope_service import (
            propose_indicator_update, list_pending_updates,
        )
        pending = propose_indicator_update(
            db, project_id=project.id, dc_anchor_id="DC.PEND.1",
            proposed_by=user.id, dimension="ppsd",
            proposed_value="on_par", current_value="basic",
            rationale="Improvement observed",
        )
        db.flush()
        assert pending.id is not None
        assert pending.status == "pending"

        updates = list_pending_updates(db, project_id=project.id,
                                       dc_anchor_id="DC.PEND.1")
        assert len(updates) == 1
        assert updates[0]["proposed_value"] == "on_par"

    def test_approve_sets_status(self, db, project, user, admin):
        from packages.projects.services.scope_service import (
            propose_indicator_update, approve_pending_update,
        )
        pending = propose_indicator_update(
            db, project_id=project.id, dc_anchor_id="DC.PEND.2",
            proposed_by=user.id, dimension="ppsd", proposed_value="leading",
        )
        db.flush()

        with self._mock_state_update():
            result = approve_pending_update(
                db, pending_id=pending.id, project_id=project.id,
                reviewed_by=admin.id, review_note="Confirmed by site visit",
            )
        db.flush()

        assert result["status"] == "approved"
        db.refresh(pending)
        assert pending.status == "approved"
        assert pending.reviewed_by == admin.id

    def test_reject_sets_status(self, db, project, user, admin):
        from packages.projects.services.scope_service import (
            propose_indicator_update, reject_pending_update,
        )
        pending = propose_indicator_update(
            db, project_id=project.id, dc_anchor_id="DC.PEND.3",
            proposed_by=user.id, dimension="budget", proposed_value="funded",
        )
        db.flush()

        result = reject_pending_update(
            db, pending_id=pending.id, project_id=project.id,
            reviewed_by=admin.id, review_note="Not evidenced",
        )
        db.flush()

        assert result["status"] == "rejected"

    def test_double_approve_raises(self, db, project, user, admin):
        from packages.projects.services.scope_service import (
            propose_indicator_update, approve_pending_update,
        )
        pending = propose_indicator_update(
            db, project_id=project.id, dc_anchor_id="DC.PEND.4",
            proposed_by=user.id, dimension="ppsd", proposed_value="on_par",
        )
        db.flush()

        with self._mock_state_update():
            approve_pending_update(
                db, pending_id=pending.id, project_id=project.id,
                reviewed_by=admin.id,
            )
        db.flush()

        with pytest.raises(ValueError, match="already"):
            with self._mock_state_update():
                approve_pending_update(
                    db, pending_id=pending.id, project_id=project.id,
                    reviewed_by=admin.id,
                )

    def test_expire_stale_pending(self, db, project, user):
        from packages.projects.services.scope_service import (
            propose_indicator_update, expire_stale_pending,
        )
        pending = propose_indicator_update(
            db, project_id=project.id, dc_anchor_id="DC.PEND.5",
            proposed_by=user.id, dimension="ppsd", proposed_value="basic",
            ttl_days=0,   # expires immediately
        )
        # Force expiry in the past
        pending.expires_at = datetime.utcnow() - timedelta(seconds=1)
        db.flush()

        count = expire_stale_pending(db)
        db.flush()
        assert count >= 1

        db.refresh(pending)
        assert pending.status == "expired"

    def test_pending_summary(self, db, project, user):
        from packages.projects.services.scope_service import (
            propose_indicator_update, get_pending_summary,
        )
        propose_indicator_update(
            db, project_id=project.id, dc_anchor_id="DC.SUMM.1",
            proposed_by=user.id, dimension="ppsd", proposed_value="on_par",
        )
        propose_indicator_update(
            db, project_id=project.id, dc_anchor_id="DC.SUMM.1",
            proposed_by=user.id, dimension="budget", proposed_value="funded",
        )
        db.flush()

        summary = get_pending_summary(db, project_id=project.id)
        assert summary["total_pending"] >= 2
        assert "DC.SUMM.1" in summary["by_anchor"]
