"""Tests for glossary domain service — project domain activation and cross-domain search."""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from core.models import Base, User, GlossaryTerm, GlossaryDefinition, Project

from packages.glossary.services import domain_service


@pytest.fixture
def engine():
    eng = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(eng)
    return eng


@pytest.fixture
def db(engine):
    Session = sessionmaker(bind=engine)
    session = Session()
    yield session
    session.close()


@pytest.fixture
def user(db):
    u = User(username="admin", password_hash="x", role="admin", display_name="Admin", active=True)
    db.add(u)
    db.flush()
    return u


@pytest.fixture
def project(db, user):
    p = Project(name="Test Project", tenant_id="default")
    db.add(p)
    db.flush()
    return p


@pytest.fixture
def dom_terms(db, user):
    """Create some DOM terms."""
    terms = []
    for name in ["Data Governance", "Data Quality", "Data Architecture"]:
        t = GlossaryTerm(term=name, domain="DOM", tenant_id="default", created_by=user.id)
        db.add(t)
        db.flush()
        db.add(GlossaryDefinition(term_id=t.id, language="en", definition=f"Def of {name}"))
        terms.append(t)
    db.flush()
    return terms


@pytest.fixture
def dama_terms(db, user):
    """Create some DAMA terms."""
    terms = []
    for name in ["Master Data", "Metadata Management"]:
        t = GlossaryTerm(term=name, domain="DAMA", tenant_id="default", created_by=user.id)
        db.add(t)
        db.flush()
        db.add(GlossaryDefinition(term_id=t.id, language="en", definition=f"Def of {name}"))
        terms.append(t)
    db.flush()
    return terms


class TestListAllDomains:
    def test_returns_domains_with_counts(self, db, dom_terms, dama_terms):
        result = domain_service.list_all_domains(db)
        assert len(result) == 2
        dom = next(r for r in result if r["domain"] == "DOM")
        dama = next(r for r in result if r["domain"] == "DAMA")
        assert dom["term_count"] == 3
        assert dom["is_system"] is True
        assert dama["term_count"] == 2
        assert dama["is_system"] is False

    def test_empty(self, db):
        result = domain_service.list_all_domains(db)
        assert result == []


class TestProjectActivation:
    def test_activate_domain(self, db, project):
        ok = domain_service.activate_domain(db, project.id, "DOM")
        assert ok is True

    def test_activate_duplicate(self, db, project):
        domain_service.activate_domain(db, project.id, "DOM")
        db.flush()
        ok = domain_service.activate_domain(db, project.id, "DOM")
        assert ok is False

    def test_get_project_domains(self, db, project):
        domain_service.activate_domain(db, project.id, "DOM")
        domain_service.activate_domain(db, project.id, "DAMA")
        db.flush()
        domains = domain_service.get_project_domains(db, project.id)
        assert "DOM" in domains
        assert "DAMA" in domains

    def test_deactivate_domain(self, db, project):
        domain_service.activate_domain(db, project.id, "DAMA")
        db.flush()
        ok = domain_service.deactivate_domain(db, project.id, "DAMA")
        assert ok is True

    def test_cannot_deactivate_system(self, db, project):
        domain_service.activate_domain(db, project.id, "DOM")
        db.flush()
        ok = domain_service.deactivate_domain(db, project.id, "DOM")
        assert ok is False

    def test_ensure_default(self, db, project):
        domain_service.ensure_project_default_domains(db, project.id)
        db.flush()
        domains = domain_service.get_project_domains(db, project.id)
        assert "DOM" in domains


class TestCrossDomainSearch:
    def test_finds_in_other_domain(self, db, user, dom_terms, dama_terms):
        # Add a term with same name in both domains
        dup = GlossaryTerm(term="Data Quality", domain="DAMA", tenant_id="default", created_by=user.id)
        db.add(dup)
        db.flush()
        db.add(GlossaryDefinition(term_id=dup.id, language="en", definition="DAMA DQ def"))
        db.flush()

        results = domain_service.cross_domain_search(
            db, tenant_id="default", term_text="Data Quality", exclude_domains=["DOM"]
        )
        assert len(results) == 1
        assert results[0]["domain"] == "DAMA"

    def test_no_results(self, db, dom_terms):
        results = domain_service.cross_domain_search(
            db, tenant_id="default", term_text="Data Governance", exclude_domains=["DOM"]
        )
        assert len(results) == 0

    def test_case_insensitive(self, db, dom_terms):
        results = domain_service.cross_domain_search(
            db, tenant_id="default", term_text="data governance"
        )
        assert len(results) >= 1
