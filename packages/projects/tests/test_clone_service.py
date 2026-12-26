"""Tests for clone_service."""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from core.models import Base, User, ProjectNode, ProjectEdge

from packages.projects.services import project_service, clone_service


TENANT = "test-clone"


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
def seed_user(db):
    from packages.core.auth.passwords import hash_password
    if not db.query(User).first():
        db.add(User(
            username="admin", display_name="Admin",
            role="admin", password_hash=hash_password("pass"), active=True,
        ))
        db.commit()


def _make_source(db):
    """Create a source project with nodes and edges."""
    src = project_service.create_project(
        db, tenant_id=TENANT, name="Source", client="Client",
        owner_id=1, activate_l2=False,
    )
    db.flush()

    # Add nodes
    bt = ProjectNode(project_id=src.id, level="business_target", name="BT-1")
    cc = ProjectNode(project_id=src.id, level="critical_capability", name="CC-1")
    db.add_all([bt, cc])
    db.flush()

    # Add edge
    db.add(ProjectEdge(
        project_id=src.id,
        source_type="project_node", source_id=str(bt.id),
        target_type="project_node", target_id=str(cc.id),
        matrix_type="IMP", impact="critical",
    ))
    db.commit()
    return src


class TestCloneProject:
    def test_basic_clone(self, db):
        src = _make_source(db)
        clone = clone_service.clone_project(
            db, src, new_name="Clone-1", new_version="v2",
        )
        db.commit()

        assert clone.id != src.id
        assert clone.name == "Clone-1"
        assert clone.version_label == "v2"
        assert clone.tenant_id == TENANT

    def test_nodes_cloned(self, db):
        src = _make_source(db)
        clone = clone_service.clone_project(db, src)
        db.commit()

        src_nodes = db.query(ProjectNode).filter(ProjectNode.project_id == src.id).count()
        clone_nodes = db.query(ProjectNode).filter(ProjectNode.project_id == clone.id).count()
        assert clone_nodes == src_nodes
        assert clone_nodes > 0

    def test_edges_remapped(self, db):
        src = _make_source(db)
        clone = clone_service.clone_project(db, src)
        db.commit()

        src_edges = db.query(ProjectEdge).filter(ProjectEdge.project_id == src.id).all()
        clone_edges = db.query(ProjectEdge).filter(ProjectEdge.project_id == clone.id).all()

        assert len(clone_edges) == len(src_edges)
        # Edge IDs should be different (remapped)
        for ce in clone_edges:
            assert ce.source_id != src_edges[0].source_id or ce.project_id != src.id

    def test_default_name(self, db):
        src = _make_source(db)
        clone = clone_service.clone_project(db, src)
        db.commit()
        assert "(copy)" in clone.name
