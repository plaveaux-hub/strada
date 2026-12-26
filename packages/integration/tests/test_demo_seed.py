"""The demo project activates real taxonomy capabilities in the four macro-processes (ids were stale until 30 Nov 2026)."""
from core.models import DOMActivation, ProjectEdge, User
from api.routes.onboarding import _DEMO_DCS, _seed_demo_project
from core.models import DOMNode


def test_demo_dcs_exist_and_cover_the_four_macro_processes(client, db_session):
    ids = [d for d, _ in _DEMO_DCS]
    assert db_session.query(DOMNode).filter(DOMNode.id.in_(ids)).count() == len(ids)
    assert {d.split(".")[0] for d in ids} == {"GOVERN", "MANAGE", "BUILD", "RUN"}
    admin = db_session.query(User).filter(User.username == "admin").first()
    res = _seed_demo_project(db_session, admin.id, "Admin")
    pid = res["project_id"] if isinstance(res, dict) and "project_id" in res else res.get("id")
    acts = db_session.query(DOMActivation).filter(DOMActivation.project_id == pid).count()
    assert acts == len(ids)
    dc_edges = db_session.query(ProjectEdge).filter(ProjectEdge.project_id == pid,
                                                     ProjectEdge.target_type == "dom_node").all()
    assert {e.target_id for e in dc_edges} <= set(ids) and len(dc_edges) == 4
    assert db_session.query(ProjectEdge).filter(ProjectEdge.project_id == pid).count() == 14
    from packages.projects.services.project_service import get_project_stats
    stats = get_project_stats(db_session, pid)          # the elements were stored under codes no screen reads
    assert {k: v for k, v in stats["counts"].items() if v} == dict.fromkeys(
        ("business_target", "critical_capability", "business_process", "realization"), 3)
    assert {k: m["scored"] for k, m in stats["matrix_stats"].items()} == {"bt_cc": 4, "cc_bp": 3, "bp_dc": 4, "dc_re": 3}


def test_training_seed_dcs_exist(client, db_session):
    import importlib.util, pathlib
    spec = importlib.util.spec_from_file_location("training_seed", pathlib.Path("seeds/training_seed.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    ids = [d for d, _ in mod.TRAINING_DCS]
    assert db_session.query(DOMNode).filter(DOMNode.id.in_(ids)).count() == len(ids)
    assert {d.split(".")[0] for d in ids} == {"GOVERN", "MANAGE", "BUILD", "RUN"}
    assert all(s["dc_anchor_id"] in ids for s in mod.SIGNALS)
    source = pathlib.Path("seeds/training_seed.py").read_text(encoding="utf-8")
    assert '_make("business_target", name)' in source and '_make("BT"' not in source
