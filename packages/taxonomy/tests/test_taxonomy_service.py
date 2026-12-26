"""
Tests for packages.taxonomy services.
"""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.models import Base, User, Project, DOMNode, DOMActivation, DOMSection, DOMSectionItem
from packages.taxonomy.services import taxonomy_service


@pytest.fixture
def db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()

    user = User(id=1, username="tester", display_name="Tester", password_hash="x", role="admin")
    session.add(user)
    project = Project(id=1, name="Test Project", client="ACME", tenant_id="default", owner_id=1)
    session.add(project)

    # Seed DOM taxonomy: 1 macro → 2 L2s → 2 L3s each
    macro = DOMNode(id="GOVERN", level="macro_process", label_en="Data Governance", sort_order=1)
    session.add(macro)

    l2a = DOMNode(id="GOVERN.L2.1", level="l2_capability", label_en="Policy Management",
                  parent_id="GOVERN", sort_order=1, definition_en="Manage data policies")
    l2b = DOMNode(id="GOVERN.L2.2", level="l2_capability", label_en="Compliance",
                  parent_id="GOVERN", sort_order=2, definition_en="Ensure compliance")
    session.add_all([l2a, l2b])

    l3a1 = DOMNode(id="GOVERN.L2.1.L3.1", level="l3_sub_capability", label_en="Policy Definition",
                   parent_id="GOVERN.L2.1", sort_order=1)
    l3a2 = DOMNode(id="GOVERN.L2.1.L3.2", level="l3_sub_capability", label_en="Policy Review",
                   parent_id="GOVERN.L2.1", sort_order=2)
    l3b1 = DOMNode(id="GOVERN.L2.2.L3.1", level="l3_sub_capability", label_en="Regulatory Tracking",
                   parent_id="GOVERN.L2.2", sort_order=1)
    session.add_all([l3a1, l3a2, l3b1])

    session.commit()
    yield session
    session.close()


class TestTaxonomyTree:
    def test_returns_rows(self, db):
        rows = taxonomy_service.get_taxonomy_tree(db)
        assert len(rows) > 0
        l1_rows = [r for r in rows if r["type"] == "L1"]
        l2_rows = [r for r in rows if r["type"] == "L2"]
        assert len(l1_rows) == 2  # Policy Management + Compliance
        assert len(l2_rows) == 3  # 2 under L2.1 + 1 under L2.2

    def test_macro_label(self, db):
        rows = taxonomy_service.get_taxonomy_tree(db)
        assert rows[0]["macro"] == "GOVERNANCE"

    def test_first_in_macro(self, db):
        rows = taxonomy_service.get_taxonomy_tree(db)
        l1_rows = [r for r in rows if r["type"] == "L1"]
        assert l1_rows[0]["is_first_l1_in_macro"] is True
        assert l1_rows[1]["is_first_l1_in_macro"] is False


class TestProjectCapabilities:
    def test_no_activations(self, db):
        rows = taxonomy_service.get_project_capabilities(db, project_id=1)
        l1_rows = [r for r in rows if r["type"] == "L1"]
        assert all(r["active"] is False for r in l1_rows)

    def test_with_activation(self, db):
        db.add(DOMActivation(project_id=1, dom_node_id="GOVERN.L2.1", active=True, driver="baseline"))
        db.commit()
        rows = taxonomy_service.get_project_capabilities(db, project_id=1)
        l1_rows = [r for r in rows if r["type"] == "L1"]
        assert l1_rows[0]["active"] is True
        assert l1_rows[1]["active"] is False


class TestToggleActivation:
    def test_create_new(self, db):
        result = taxonomy_service.toggle_activation(db, project_id=1, dom_node_id="GOVERN.L2.1")
        db.commit()
        assert result["active"] is True
        assert result["label"] == "Policy Management"

    def test_toggle_existing(self, db):
        taxonomy_service.toggle_activation(db, project_id=1, dom_node_id="GOVERN.L2.1")
        db.commit()
        result = taxonomy_service.toggle_activation(db, project_id=1, dom_node_id="GOVERN.L2.1")
        db.commit()
        assert result["active"] is False

    def test_explicit_set(self, db):
        result = taxonomy_service.toggle_activation(db, project_id=1, dom_node_id="GOVERN.L2.1", active=True)
        db.commit()
        assert result["active"] is True
        result = taxonomy_service.toggle_activation(db, project_id=1, dom_node_id="GOVERN.L2.1", active=True)
        db.commit()
        assert result["active"] is True  # stays True, not toggled


class TestToggleDrilldown:
    def test_toggle(self, db):
        db.add(DOMActivation(project_id=1, dom_node_id="GOVERN.L2.1", active=True, driver="baseline"))
        db.commit()
        result = taxonomy_service.toggle_drilldown(db, project_id=1, dom_node_id="GOVERN.L2.1")
        db.commit()
        assert result["drill_down"] is True

    def test_not_found(self, db):
        result = taxonomy_service.toggle_drilldown(db, project_id=1, dom_node_id="NONEXIST")
        assert result.get("error")


class TestNodeSections:
    def test_with_sections(self, db):
        sec = DOMSection(dom_node_id="GOVERN.L2.1", section_number=1,
                         section_label="Definition", section_category="Identity")
        db.add(sec)
        db.flush()
        item = DOMSectionItem(section_id=sec.id, item_order=1, item_text="Define policies")
        db.add(item)
        db.commit()

        result = taxonomy_service.get_node_sections(db, node_id="GOVERN.L2.1")
        assert result is not None
        assert result["node"]["label_en"] == "Policy Management"
        assert len(result["sections"]) == 1
        assert len(result["sections"][0]["items"]) == 1

    def test_not_found(self, db):
        result = taxonomy_service.get_node_sections(db, node_id="NONEXIST")
        assert result is None


class TestStats:
    def test_taxonomy_stats(self, db):
        stats = taxonomy_service.get_taxonomy_stats(db)
        assert stats["macro_processes"] == 1
        assert stats["l2_capabilities"] == 2
        assert stats["l3_sub_capabilities"] == 3
        assert stats["total"] == 6

    def test_activation_stats(self, db):
        db.add(DOMActivation(project_id=1, dom_node_id="GOVERN.L2.1", active=True, driver="baseline"))
        db.add(DOMActivation(project_id=1, dom_node_id="GOVERN.L2.2", active=False, driver="baseline"))
        db.commit()
        stats = taxonomy_service.get_activation_stats(db, project_id=1)
        assert stats["total_activations"] == 2
        assert stats["active"] == 1
        assert stats["inactive"] == 1
