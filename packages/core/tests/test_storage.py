"""Tests for packages.core.database.StorageProvider."""

import pytest
from sqlalchemy import Column, Integer, String
from sqlalchemy.orm import declarative_base

from packages.core.config.settings import reset_config
from packages.core.database.provider import StorageProvider

Base = declarative_base()


class SampleEntity(Base):
    __tablename__ = "test_items"
    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(100), nullable=False)


@pytest.fixture
def storage(tmp_path):
    """Create a StorageProvider with an in-memory SQLite database."""
    reset_config()
    provider = StorageProvider(db_url="sqlite:///:memory:")
    provider.init_schema(Base)
    yield provider
    provider.dispose()


class TestStorageProvider:
    def test_get_engine_returns_engine(self, storage):
        engine = storage.get_engine()
        assert engine is not None
        assert "sqlite" in str(engine.url)

    def test_get_session_context_manager(self, storage):
        with storage.get_session() as db:
            db.add(SampleEntity(name="test_item"))
        # Auto-committed — verify it persisted
        with storage.get_session() as db:
            items = db.query(SampleEntity).all()
            assert len(items) == 1
            assert items[0].name == "test_item"

    def test_session_rollback_on_exception(self, storage):
        with storage.get_session() as db:
            db.add(SampleEntity(name="will_persist"))

        with pytest.raises(ValueError):
            with storage.get_session() as db:
                db.add(SampleEntity(name="will_rollback"))
                raise ValueError("simulated error")

        with storage.get_session() as db:
            items = db.query(SampleEntity).all()
            assert len(items) == 1  # Only the first one persisted
            assert items[0].name == "will_persist"

    def test_session_no_autocommit(self, storage):
        session = storage.session_no_autocommit()
        try:
            session.add(SampleEntity(name="manual"))
            session.commit()
        finally:
            session.close()

        with storage.get_session() as db:
            assert db.query(SampleEntity).count() == 1

    def test_init_schema_creates_tables(self, storage):
        with storage.get_session() as db:
            # Table should exist after init_schema
            result = db.execute(
                __import__("sqlalchemy").text(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name='test_items'"
                )
            )
            assert result.fetchone() is not None

    def test_dispose_cleans_up(self, storage):
        storage.dispose()
        assert storage._engine is None
        assert storage._session_factory is None

    def test_dependency_returns_callable(self, storage):
        dep = storage.dependency()
        assert callable(dep)
