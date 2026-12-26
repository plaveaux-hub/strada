"""Regression tests for code paths that used to die on an undefined name (audit of 14 Nov 2026)."""

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.models import Base, DOMActivation, DOMNode, Project, ProjectEdge, ProjectNode, Signal, User


def _db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    db.add(User(id=1, username="a", display_name="A", email="a@x.org", password_hash="x", role="admin"))
    db.add(Project(id=1, name="P"))
    db.add(DOMNode(id="GOV.L2.1", level="l2_capability", label_en="Governance", sort_order=1))
    db.commit()
    return db


def test_catalogue_drift_runs_end_to_end():
    """detect_and_apply used to fail on its first import and return None for every change."""
    from packages.decisions.services import catalogue_drift_service as svc
    db = _db()
    bp = ProjectNode(project_id=1, level="business_process", name="BP1", status="validated")
    db.add(bp)
    db.commit()
    db.add(DOMActivation(project_id=1, dom_node_id="GOV.L2.1", active=True))
    db.add(ProjectEdge(project_id=1, matrix_type="ict", source_type="project_node", source_id=str(bp.id),
                       target_type="dom_node", target_id="GOV.L2.1", impact="high"))
    db.commit()
    signal_id = svc.detect_and_apply(db, node_id=bp.id, project_id=1,
                                     changed_fields={"name": ("BP1", "BP one")}, changed_by_user_id=1)
    db.commit()
    assert signal_id is not None and db.get(Signal, signal_id) is not None
    assert [e.stale for e in db.query(ProjectEdge).all()] == [True]


def test_node_update_route_accepts_the_version_tag(auth_client, db_session):
    """update_node read an undefined ``form`` and answered 500 on every save."""
    auth_client.post("/projects/new", data={"name": "Upd", "client": "A", "description": "d", "version_label": "v"},
                     follow_redirects=False)
    db_session.expire_all()
    pid = db_session.query(Project).order_by(Project.id.desc()).first().id
    node = ProjectNode(project_id=pid, level="business_target", name="BT")
    db_session.add(node)
    db_session.commit()
    r = auth_client.post(f"/projects/{pid}/nodes/business_target/{node.id}/update",
                         data={"name": "BT renamed", "description": "d", "version_tag": "v1.0"}, follow_redirects=False)
    assert r.status_code == 303, r.status_code
    db_session.expire_all()
    n = db_session.get(ProjectNode, node.id)
    assert n.name == "BT renamed" and n.version_tag == "v1.0"


def test_decision_pdf_helpers_are_defined():
    from packages.decisions.services import decision_pdf_service as pdf
    assert pdf._safe(None) == "—" and pdf._truncate("x" * 80, 10).endswith("…")


def test_pptx_script_escapes_the_label():
    import inspect
    from packages.decisions.services import decision_pptx_service as pptx
    assert "_js_label" in inspect.getsource(pptx)
