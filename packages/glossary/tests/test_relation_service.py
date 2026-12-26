"""Tests for relation_service."""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.models import Base, User
from packages.glossary.models import GlossaryRelation
from packages.glossary.services import relation_service, term_service


TENANT = "test-tenant"


@pytest.fixture
def db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    session.add(User(id=1, username="tester", display_name="Tester", role="admin", password_hash="test_hash"))
    session.commit()
    yield session
    session.close()


@pytest.fixture
def two_terms(db):
    t1 = term_service.create_term(db, tenant_id=TENANT, term="Data Lake", created_by=1)
    t2 = term_service.create_term(db, tenant_id=TENANT, term="Data Warehouse", created_by=1)
    db.commit()
    return t1, t2


class TestAddRelation:
    def test_basic(self, db, two_terms):
        t1, t2 = two_terms
        rel = relation_service.add_relation(
            db, t1, t2, relation_type="broader", created_by=1
        )
        db.commit()
        assert rel.id is not None
        assert rel.source_term_id == t1.id
        assert rel.target_term_id == t2.id
        assert rel.relation_type == "broader"

    def test_self_relation_raises(self, db, two_terms):
        t1, _ = two_terms
        with pytest.raises(ValueError, match="self"):
            relation_service.add_relation(db, t1, t1, relation_type="related", created_by=1)

    def test_duplicate_raises(self, db, two_terms):
        t1, t2 = two_terms
        relation_service.add_relation(db, t1, t2, relation_type="broader", created_by=1)
        db.commit()
        with pytest.raises(ValueError, match="already exists"):
            relation_service.add_relation(db, t1, t2, relation_type="broader", created_by=1)


class TestRemoveRelation:
    def test_remove(self, db, two_terms):
        t1, t2 = two_terms
        rel = relation_service.add_relation(db, t1, t2, relation_type="related", created_by=1)
        db.commit()
        relation_service.remove_relation(db, rel)
        db.commit()
        assert db.query(GlossaryRelation).count() == 0


class TestGraphData:
    def test_empty(self, db):
        data = relation_service.get_graph_data(db, TENANT)
        assert data == {"nodes": [], "links": []}

    def test_with_relations(self, db, two_terms):
        t1, t2 = two_terms
        relation_service.add_relation(db, t1, t2, relation_type="broader", created_by=1)
        db.commit()
        data = relation_service.get_graph_data(db, TENANT, center_id=t1.id)
        assert len(data["nodes"]) == 2
        assert len(data["links"]) >= 1
