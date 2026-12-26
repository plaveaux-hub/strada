"""Tests for workflow_service."""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.models import Base, User
from packages.glossary.models import GlossaryNotification
from packages.glossary.services import workflow_service, term_service


TENANT = "test-tenant"


@pytest.fixture
def db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    session.add(User(id=1, username="admin", display_name="Admin", role="admin", password_hash="test_hash"))
    session.add(User(id=2, username="analyst", display_name="Analyst", role="analyst", password_hash="test_hash"))
    session.commit()
    yield session
    session.close()


@pytest.fixture
def draft_term(db):
    t = term_service.create_term(db, tenant_id=TENANT, term="Test Term", created_by=2, owner_id=2)
    db.commit()
    return t


class TestSubmitForValidation:
    def test_sends_notifications(self, db, draft_term):
        workflow_service.submit_for_validation(
            db, draft_term, submitted_by=2, submitter_name="Analyst",
            admin_user_ids=[1],
        )
        db.commit()
        notifs = db.query(GlossaryNotification).all()
        assert len(notifs) == 1  # admin only (owner == submitter)
        assert notifs[0].notification_type == "validation_requested"
        assert notifs[0].tenant_id == TENANT

    def test_rejects_non_draft(self, db, draft_term):
        draft_term.status = "validated"
        db.commit()
        with pytest.raises(ValueError, match="draft"):
            workflow_service.submit_for_validation(
                db, draft_term, submitted_by=2, submitter_name="A", admin_user_ids=[1]
            )


class TestValidateTerm:
    def test_sets_validated(self, db, draft_term):
        old = workflow_service.validate_term(db, draft_term, validator_id=1, validator_name="Admin")
        db.commit()
        assert old == "draft"
        assert draft_term.status == "validated"
        assert draft_term.validator_id == 1
        assert draft_term.validated_at is not None

    def test_notifies_creator(self, db, draft_term):
        workflow_service.validate_term(db, draft_term, validator_id=1, validator_name="Admin")
        db.commit()
        notifs = db.query(GlossaryNotification).filter(
            GlossaryNotification.user_id == 2
        ).all()
        assert len(notifs) == 1
        assert notifs[0].notification_type == "validation_complete"


class TestArchiveTerm:
    def test_archives(self, db, draft_term):
        old = workflow_service.archive_term(db, draft_term)
        assert old == "draft"
        assert draft_term.status == "archived"


class TestRestoreStatus:
    def test_restore_to_draft(self, db, draft_term):
        draft_term.status = "archived"
        db.commit()
        old = workflow_service.restore_status(db, draft_term, "draft")
        assert old == "archived"
        assert draft_term.status == "draft"

    def test_invalid_status_defaults_to_draft(self, db, draft_term):
        draft_term.status = "archived"
        workflow_service.restore_status(db, draft_term, "bogus")
        assert draft_term.status == "draft"


class TestNotifications:
    def test_mark_read(self, db, draft_term):
        n = GlossaryNotification(
            tenant_id=TENANT, user_id=1, term_id=draft_term.id,
            notification_type="test", title="Test",
        )
        db.add(n)
        db.commit()
        workflow_service.mark_notification_read(db, n)
        db.commit()
        assert n.read is True
        assert n.read_at is not None

    def test_mark_all_read(self, db, draft_term):
        for i in range(3):
            db.add(GlossaryNotification(
                tenant_id=TENANT, user_id=1, term_id=draft_term.id,
                notification_type="test", title=f"Test {i}",
            ))
        db.commit()
        count = workflow_service.mark_all_read(db, TENANT, 1)
        db.commit()
        assert count == 3
