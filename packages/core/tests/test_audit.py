"""Tests for packages.core.audit.logger."""

import pytest
from sqlalchemy import Column, Integer, String, DateTime, Text
from sqlalchemy.orm import declarative_base

from packages.core.config.settings import reset_config
from packages.core.database.provider import StorageProvider
from packages.core.audit.logger import log_action

Base = declarative_base()


class FakeAuditLog(Base):
    """Minimal audit log table for testing."""
    __tablename__ = "test_audit_log"
    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, nullable=False)
    timestamp = Column(DateTime, nullable=False)
    action = Column(String(30), nullable=False)
    entity_type = Column(String(50))
    entity_id = Column(String(50))
    project_id = Column(Integer)
    description = Column(Text, nullable=False)


@pytest.fixture
def storage():
    reset_config()
    provider = StorageProvider(db_url="sqlite:///:memory:")
    provider.init_schema(Base)
    yield provider
    provider.dispose()


class TestLogAction:
    def test_creates_audit_entry(self, storage):
        with storage.get_session() as db:
            log_action(
                db=db,
                audit_class=FakeAuditLog,
                user_id=1,
                action="created",
                description="Created project 'Test'",
                entity_type="project",
                entity_id="42",
                project_id=42,
            )

        with storage.get_session() as db:
            logs = db.query(FakeAuditLog).all()
            assert len(logs) == 1
            assert logs[0].action == "created"
            assert logs[0].user_id == 1
            assert logs[0].entity_type == "project"
            assert logs[0].entity_id == "42"
            assert logs[0].project_id == 42
            assert logs[0].description == "Created project 'Test'"
            assert logs[0].timestamp is not None

    def test_optional_fields_can_be_none(self, storage):
        with storage.get_session() as db:
            log_action(
                db=db,
                audit_class=FakeAuditLog,
                user_id=1,
                action="login",
                description="User logged in",
            )

        with storage.get_session() as db:
            log = db.query(FakeAuditLog).first()
            assert log.entity_type is None
            assert log.entity_id is None
            assert log.project_id is None

    def test_does_not_commit(self, storage):
        """Verify log_action adds to session but does not commit."""
        session = storage.session_no_autocommit()
        try:
            log_action(
                db=session,
                audit_class=FakeAuditLog,
                user_id=1,
                action="test",
                description="Should not be committed yet",
            )
            # Deliberately do NOT commit
            session.rollback()
        finally:
            session.close()

        with storage.get_session() as db:
            assert db.query(FakeAuditLog).count() == 0
