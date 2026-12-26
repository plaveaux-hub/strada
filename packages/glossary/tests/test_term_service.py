"""Tests for term_service."""

import pytest
import json
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

# Bootstrap: create tables in memory
from core.models import Base, User
from packages.glossary.services import term_service


@pytest.fixture
def db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()

    # Seed a user
    user = User(id=1, username="tester", display_name="Test User", role="admin", password_hash="test_hash")
    session.add(user)
    session.commit()

    yield session
    session.close()


TENANT = "test-tenant"


class TestCreateTerm:
    def test_basic_creation(self, db):
        term = term_service.create_term(
            db, tenant_id=TENANT, term="Data Quality",
            created_by=1,
        )
        db.commit()
        assert term.id is not None
        assert term.term == "Data Quality"
        assert term.tenant_id == TENANT
        assert term.status == "draft"
        assert term.created_by == 1

    def test_with_all_fields(self, db):
        term = term_service.create_term(
            db, tenant_id=TENANT, term="MDM",
            term_type="acronym",
            abbreviation="MDM",
            domain="Data Management",
            owner_id=1,
            tags=["master-data", "governance"],
            created_by=1,
        )
        db.commit()
        assert term.term_type == "acronym"
        assert term.abbreviation == "MDM"
        assert term.domain == "Data Management"
        assert json.loads(term.tags) == ["master-data", "governance"]

    def test_strips_whitespace(self, db):
        term = term_service.create_term(
            db, tenant_id=TENANT, term="  Metadata  ",
            abbreviation="  MD  ",
            domain="  IT  ",
            created_by=1,
        )
        db.commit()
        assert term.term == "Metadata"
        assert term.abbreviation == "MD"
        assert term.domain == "IT"


class TestGetTerm:
    def test_found(self, db):
        created = term_service.create_term(db, tenant_id=TENANT, term="ETL", created_by=1)
        db.commit()
        found = term_service.get_term(db, created.id, tenant_id=TENANT)
        assert found is not None
        assert found.term == "ETL"

    def test_not_found(self, db):
        assert term_service.get_term(db, 9999, tenant_id=TENANT) is None

    def test_wrong_tenant(self, db):
        created = term_service.create_term(db, tenant_id=TENANT, term="API", created_by=1)
        db.commit()
        assert term_service.get_term(db, created.id, tenant_id="other") is None


class TestListTerms:
    def test_empty(self, db):
        by_letter, total = term_service.list_terms(db, TENANT)
        assert total == 0
        assert by_letter == {}

    def test_grouped_by_letter(self, db):
        for name in ["Alpha", "Beta", "Gamma", "Apple"]:
            term_service.create_term(db, tenant_id=TENANT, term=name, created_by=1)
        db.commit()
        by_letter, total = term_service.list_terms(db, TENANT)
        assert total == 4
        assert len(by_letter["A"]) == 2
        assert len(by_letter["B"]) == 1
        assert len(by_letter["G"]) == 1

    def test_status_filter(self, db):
        t1 = term_service.create_term(db, tenant_id=TENANT, term="Draft1", created_by=1)
        t2 = term_service.create_term(db, tenant_id=TENANT, term="Valid1", created_by=1)
        t2.status = "validated"
        db.commit()
        _, total = term_service.list_terms(db, TENANT, status="validated")
        assert total == 1


class TestSearchTerms:
    def test_minimum_length(self, db):
        term_service.create_term(db, tenant_id=TENANT, term="API", created_by=1)
        db.commit()
        assert term_service.search_terms(db, TENANT, "A") == []
        results = term_service.search_terms(db, TENANT, "AP")
        assert len(results) == 1
        assert results[0]["term"] == "API"


class TestUpdateTerm:
    def test_tracks_changes(self, db):
        term = term_service.create_term(db, tenant_id=TENANT, term="Old Name", created_by=1)
        db.commit()
        changes = term_service.update_term(db, term, user_id=1, updates={"term": "New Name"})
        assert len(changes) == 1
        assert changes[0] == ("term", "Old Name", "New Name")
        assert term.term == "New Name"

    def test_no_change_returns_empty(self, db):
        term = term_service.create_term(db, tenant_id=TENANT, term="Same", created_by=1)
        db.commit()
        changes = term_service.update_term(db, term, user_id=1, updates={"term": "Same"})
        assert changes == []


class TestDetectSynonyms:
    def test_finds_exact_match(self, db):
        term_service.create_term(db, tenant_id=TENANT, term="Master Data", created_by=1)
        db.commit()
        found = term_service.detect_synonyms(db, TENANT, "master data")
        assert len(found) == 1

    def test_excludes_self(self, db):
        t = term_service.create_term(db, tenant_id=TENANT, term="Unique", created_by=1)
        db.commit()
        found = term_service.detect_synonyms(db, TENANT, "Unique", exclude_id=t.id)
        assert len(found) == 0


class TestGetStatusCounts:
    def test_counts(self, db):
        term_service.create_term(db, tenant_id=TENANT, term="D1", created_by=1)
        term_service.create_term(db, tenant_id=TENANT, term="D2", created_by=1)
        t3 = term_service.create_term(db, tenant_id=TENANT, term="V1", created_by=1)
        t3.status = "validated"
        db.commit()
        counts = term_service.get_status_counts(db, TENANT)
        assert counts["draft"] == 2
        assert counts["validated"] == 1
        assert counts["archived"] == 0
