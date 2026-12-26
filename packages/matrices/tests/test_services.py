"""Tests for matrix services: edge_service and node_service."""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from core.models import Base, User, ProjectNode, ProjectEdge

from packages.matrices.services import edge_service, node_service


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
def seed(db):
    from packages.core.auth.passwords import hash_password
    if not db.query(User).first():
        db.add(User(
            username="admin", display_name="Admin",
            role="admin", password_hash=hash_password("pass"), active=True,
        ))
        db.commit()


def _make_project(db):
    from packages.projects.services import project_service
    p = project_service.create_project(
        db, tenant_id="test", name="MatrixTest", activate_l2=False,
    )
    db.commit()
    return p


class TestScoreCell:
    def test_create_new_edge(self, db):
        p = _make_project(db)
        bt = ProjectNode(project_id=p.id, level="business_target", name="BT-1")
        cc = ProjectNode(project_id=p.id, level="critical_capability", name="CC-1")
        db.add_all([bt, cc])
        db.flush()

        edge = edge_service.score_cell(
            db, p.id, "bt_cc",
            source_type="project_node", source_id=str(bt.id),
            target_type="project_node", target_id=str(cc.id),
            scores={"impact": "critical", "impact_note": "Very important"},
        )
        db.commit()
        assert edge.id is not None
        assert edge.impact == "critical"
        assert edge.impact_note == "Very important"
        assert edge.matrix_type == "IMP"

    def test_update_existing_edge(self, db):
        p = _make_project(db)
        bt = ProjectNode(project_id=p.id, level="business_target", name="BT-U")
        cc = ProjectNode(project_id=p.id, level="critical_capability", name="CC-U")
        db.add_all([bt, cc])
        db.flush()

        edge1 = edge_service.score_cell(
            db, p.id, "bt_cc",
            source_type="project_node", source_id=str(bt.id),
            target_type="project_node", target_id=str(cc.id),
            scores={"impact": "critical"},
        )
        db.commit()

        edge2 = edge_service.score_cell(
            db, p.id, "bt_cc",
            source_type="project_node", source_id=str(bt.id),
            target_type="project_node", target_id=str(cc.id),
            scores={"impact": "significant"},
        )
        db.commit()
        assert edge1.id == edge2.id
        assert edge2.impact == "significant"

    def test_invalid_matrix_key(self, db):
        p = _make_project(db)
        with pytest.raises(ValueError, match="Unknown matrix"):
            edge_service.score_cell(
                db, p.id, "invalid_key",
                source_type="x", source_id="1",
                target_type="y", target_id="2",
                scores={},
            )


class TestBatchScore:
    def test_batch(self, db):
        p = _make_project(db)
        bt = ProjectNode(project_id=p.id, level="business_target", name="BT-B")
        cc1 = ProjectNode(project_id=p.id, level="critical_capability", name="CC-B1")
        cc2 = ProjectNode(project_id=p.id, level="critical_capability", name="CC-B2")
        db.add_all([bt, cc1, cc2])
        db.flush()

        cells = {
            f"project_node:{bt.id}|project_node:{cc1.id}": {"impact": "critical"},
            f"project_node:{bt.id}|project_node:{cc2.id}": {"impact": "significant"},
        }
        count = edge_service.batch_score(db, p.id, "bt_cc", cells)
        db.commit()
        assert count == 2

    def test_skips_empty(self, db):
        p = _make_project(db)
        cells = {
            "project_node:99|project_node:100": {},  # no impact → skip
        }
        count = edge_service.batch_score(db, p.id, "bt_cc", cells)
        assert count == 0


class TestEdgeMap:
    def test_lookup(self, db):
        p = _make_project(db)
        db.add(ProjectEdge(
            project_id=p.id, source_type="project_node", source_id="1",
            target_type="project_node", target_id="2", matrix_type="IMP", impact="critical",
        ))
        db.commit()
        edge_map = edge_service.get_edge_map(db, p.id, "IMP")
        assert "project_node:1|project_node:2" in edge_map
        assert edge_map["project_node:1|project_node:2"].impact == "critical"


class TestNodeService:
    def test_add_node(self, db):
        p = _make_project(db)
        node = node_service.add_node(db, p.id, "business_target", "My BT")
        db.commit()
        assert node.id is not None
        assert node.name == "My BT"
        assert node.sort_order == 1

    def test_add_increments_sort_order(self, db):
        p = _make_project(db)
        n1 = node_service.add_node(db, p.id, "business_target", "BT-A")
        n2 = node_service.add_node(db, p.id, "business_target", "BT-B")
        db.commit()
        assert n2.sort_order == n1.sort_order + 1

    def test_invalid_level(self, db):
        p = _make_project(db)
        with pytest.raises(ValueError, match="Invalid level"):
            node_service.add_node(db, p.id, "nonexistent", "Bad")

    def test_delete_reparents_children(self, db):
        p = _make_project(db)
        parent = node_service.add_node(db, p.id, "business_target", "Parent")
        db.flush()
        child = node_service.add_node(db, p.id, "business_target", "Child", parent_id=parent.id)
        db.commit()

        reparented = node_service.delete_node(db, parent)
        db.commit()
        assert reparented == 1
        assert child.parent_id is None

    def test_update_node(self, db):
        p = _make_project(db)
        node = node_service.add_node(db, p.id, "business_target", "Original")
        db.commit()

        old_name = node_service.update_node(db, node, name="Updated", description="New desc")
        assert old_name == "Original"
        assert node.name == "Updated"
        assert node.description == "New desc"

    def test_update_prevents_circular_ref(self, db):
        p = _make_project(db)
        node = node_service.add_node(db, p.id, "business_target", "Self")
        db.commit()

        node_service.update_node(db, node, name="Self", parent_id=node.id)
        # parent_id should remain unchanged (not set to self)
        assert node.parent_id != node.id

    def test_inline_edit_name(self, db):
        p = _make_project(db)
        node = node_service.add_node(db, p.id, "business_target", "Inline")
        db.commit()

        result = node_service.inline_edit(db, node, "name", "Edited")
        assert result is True
        assert node.name == "Edited"

    def test_inline_edit_invalid_field(self, db):
        p = _make_project(db)
        node = node_service.add_node(db, p.id, "business_target", "Test")
        db.commit()

        result = node_service.inline_edit(db, node, "invalid_field", "value")
        assert result is False

    def test_list_tree(self, db):
        p = _make_project(db)
        parent = node_service.add_node(db, p.id, "business_target", "Root")
        db.flush()
        child = node_service.add_node(db, p.id, "business_target", "Leaf", parent_id=parent.id)
        db.commit()

        tree = node_service.list_nodes_tree(db, p.id, "business_target")
        names = [n.name for n in tree]
        assert "Root" in names
        assert "Leaf" in names
        # Root should come before Leaf
        root_idx = next(i for i, n in enumerate(tree) if n.name == "Root")
        leaf_idx = next(i for i, n in enumerate(tree) if n.name == "Leaf")
        assert root_idx < leaf_idx
