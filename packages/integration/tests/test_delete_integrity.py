"""Every delete with foreign keys enforced (24 Dec 2026: deleting a corpus run failed when one of its scores had been
applied, the audit log still pointing at the proposal). A generic guard: each table others reference is deleted while
a row of EVERY referencing table points at it."""
import pytest
from sqlalchemy import text

from packages.integration.tests.test_document_delete_cascade import _world, db, pytestmark  # noqa: F401


def _run_world(db):
    from core.models import AnalysisRun, Signal
    _world(db)
    run = db.query(AnalysisRun).first()
    return run, db.query(Signal).filter(Signal.analysis_run_id == run.id).first()


def _fill(db, table, given):
    """Insert one row with a value in every required column."""
    from sqlalchemy import Boolean, Date, DateTime, Float, Integer
    from core.models import Base
    from core.timeutil import utcnow
    t, v = Base.metadata.tables[table], dict(given)
    for c in t.columns:
        if c.name in v or c.nullable or (c.primary_key and isinstance(c.type, Integer)) or c.foreign_keys:
            continue
        ty = c.type
        v[c.name] = (utcnow() if isinstance(ty, DateTime) else utcnow().date() if isinstance(ty, Date)
                     else False if isinstance(ty, Boolean) else 1 if isinstance(ty, (Integer, Float)) else "x")
    return db.execute(t.insert().values(**v)).inserted_primary_key[0]


def _violations(db):
    return db.execute(text("PRAGMA foreign_key_check")).fetchall()


@pytest.mark.parametrize("shadow", [False, True])
def test_a_run_is_deleted_whatever_points_at_it(db, shadow):  # noqa: F811
    from core.models import AnalysisRun, AuditLog, DecisionCase, User
    from packages.documents.services.analysis_service import delete_run
    run, sig = _run_world(db)
    uid, pid = db.query(User.id).first()[0], run.project_id
    prop = _fill(db, "score_proposals", {"analysis_run_id": run.id, "project_id": pid})
    _fill(db, "audit_log", {"user_id": uid, "proposal_id": prop, "project_id": pid})
    _fill(db, "project_edges", {"project_id": pid, "pending_proposal_id": prop, "created_by": uid})
    db.execute(text("CREATE TABLE IF NOT EXISTS golden_signals (id INTEGER PRIMARY KEY, signal_id INTEGER REFERENCES "
                    "signals(id), analysis_run_id INTEGER REFERENCES analysis_runs(id))"))     # no ORM model
    db.execute(text("INSERT INTO golden_signals (signal_id, analysis_run_id) VALUES (:s, :r)"), {"s": sig.id, "r": run.id})
    db.execute(text("ALTER TABLE document_passages ADD COLUMN analysis_run_id INTEGER REFERENCES analysis_runs(id)"))
    db.execute(text("UPDATE document_passages SET analysis_run_id = :r"), {"r": run.id})
    if shadow:
        db.execute(text("UPDATE signals SET status = 'shadow'"))
    db.commit()
    passages, cases = db.execute(text("SELECT count(*) FROM document_passages")).scalar(), db.query(DecisionCase).count()
    rid = run.id
    delete_run(db, run)
    db.commit()
    assert db.get(AnalysisRun, rid) is None and not _violations(db)
    assert db.execute(text("SELECT count(*) FROM signals WHERE analysis_run_id = :r"), {"r": rid}).scalar() == 0
    assert db.query(AuditLog).count() == 1
    assert db.query(DecisionCase).count() == cases
    assert db.execute(text("SELECT count(*) FROM document_passages")).scalar() == passages


def test_a_unit_a_term_and_a_scored_link_are_deleted_with_what_points_at_them(db):  # noqa: F811
    from core.cascade import delete_object
    from core.models import GlossaryTerm, OrgUnit, ProjectEdge, User
    run, _sig = _run_world(db)
    uid, pid = db.query(User.id).first()[0], run.project_id
    ou = _fill(db, "org_units", {"project_id": pid})
    child = _fill(db, "org_units", {"project_id": pid, "parent_id": ou})
    _fill(db, "stakeholders", {"project_id": pid, "org_unit_id": ou})
    term = _fill(db, "glossary_terms", {"created_by": uid})
    db.execute(text("UPDATE signals SET glossary_term_id = :t"), {"t": term})
    edge = _fill(db, "project_edges", {"project_id": pid, "created_by": uid})
    cr = _fill(db, "collection_runs", {"project_id": pid, "created_by": uid})
    _fill(db, "matrix_score_snapshots", {"project_id": pid, "collection_run_id": cr, "edge_id": edge})
    db.commit()
    for model, ident in ((OrgUnit, ou), (GlossaryTerm, term), (ProjectEdge, edge)):
        delete_object(db, db.get(model, ident))
        db.commit()
        assert db.get(model, ident) is None
    assert db.get(OrgUnit, child).parent_id is None and not _violations(db)
    assert db.execute(text("SELECT count(*) FROM matrix_score_snapshots")).scalar() == 1


def test_a_run_still_working_is_not_deleted():
    import inspect
    from api.routes import signal_routes
    src = inspect.getsource(signal_routes.delete_run)
    assert src.index('run.status == "running"') < src.index("analysis_service.delete_run")


def test_a_project_is_cleared_with_the_foreign_keys_on(db):  # noqa: F811
    """The "overwrite" restore empties the project first: signals, tensions and cases point at each other."""
    from core.models import DecisionCase, Signal, SignalTension, User
    from packages.core.services.backup_service import _delete_project_data
    run, sig = _run_world(db)
    pid, uid = run.project_id, db.query(User.id).first()[0]
    tension = db.query(SignalTension).first()
    if tension is not None:
        db.query(DecisionCase).update({"tension_id": tension.id})
    prop = _fill(db, "score_proposals", {"analysis_run_id": run.id, "project_id": pid})
    _fill(db, "audit_log", {"user_id": uid, "proposal_id": prop, "project_id": pid})
    db.execute(text("CREATE TABLE IF NOT EXISTS signal_calibration_log (id INTEGER PRIMARY KEY, project_id INTEGER, "
                    "signal_id INTEGER NOT NULL REFERENCES signals(id))"))
    db.execute(text("INSERT INTO signal_calibration_log (project_id, signal_id) VALUES (:p, :s)"), {"p": pid, "s": sig.id})
    db.commit()
    _delete_project_data(db, pid)
    db.commit()
    assert db.query(Signal).count() == 0 and not _violations(db)


def test_an_on_delete_cascade_is_read_from_a_column_level_reference(db):  # noqa: F811
    from core.cascade import delete_rows
    db.execute(text("CREATE TABLE zz_parent (id INTEGER PRIMARY KEY)"))
    db.execute(text("CREATE TABLE zz_child (id INTEGER PRIMARY KEY, a TEXT, p INTEGER REFERENCES zz_parent(id) "
                    "ON DELETE CASCADE, CHECK (a IS NOT NULL OR p IS NOT NULL))"))
    db.execute(text("INSERT INTO zz_parent VALUES (1)"))
    db.execute(text("INSERT INTO zz_child VALUES (1, NULL, 1)"))
    delete_rows(db, "zz_parent", [1])
    assert db.execute(text("SELECT count(*) FROM zz_child")).scalar() == 0


def test_a_deleted_project_leaves_its_journal_and_a_trace(db):  # noqa: F811
    from core.models import AuditLog, Project, User
    from packages.projects.services.project_service import delete_project
    run, _ = _run_world(db)
    pid, user = run.project_id, db.query(User).first()
    prop = _fill(db, "score_proposals", {"analysis_run_id": run.id, "project_id": pid})
    old = _fill(db, "audit_log", {"user_id": user.id, "proposal_id": prop, "project_id": pid, "description": "Scored",
                                  "rollback_available": True})
    db.commit()
    delete_project(db, db.get(Project, pid), user)
    db.rollback()                                                     # nothing may be left to the caller
    assert not _violations(db)
    kept = db.get(AuditLog, old)
    assert kept.description == f"[Deleted project #{pid} P] Scored"
    assert (kept.project_id, kept.proposal_id, kept.rollback_available) == (None, None, False)
    trace = db.query(AuditLog).filter(AuditLog.action == "deleted", AuditLog.entity_type == "project").one()
    assert trace.entity_id == str(pid) and "'P'" in trace.description
    new = Project(name="New", tenant_id="default")
    db.add(new)
    db.commit()
    assert new.id == pid                                              # SQLite reuses the id
    assert db.query(AuditLog).filter(AuditLog.project_id == new.id).count() == 0


def test_the_script_detaches_the_journal_of_projects_deleted_before(tmp_path):
    import sqlite3
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from core.models import Base, Project
    from scripts.clean_orphans import audit_of_deleted_projects, clean
    path = str(tmp_path / "a.db")
    eng = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(eng)
    with Session(eng) as s:
        _world(s)
        pid = s.query(Project.id).scalar()
        for p, text_ in ((pid, "Kept"), (77, "Created project 'Old' for client 'C'"), (77, "Archived project 'Old name'")):
            _fill(s, "audit_log", {"user_id": 1, "project_id": p, "entity_type": "project", "description": text_})
        s.commit()
    eng.dispose()
    assert audit_of_deleted_projects(sqlite3.connect(path)) == {77: ("Old name", 2)}
    assert clean(path) == {"audit_log (detached)": 2}
    conn = sqlite3.connect(path)
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == [] and audit_of_deleted_projects(conn) == {}
    assert conn.execute("SELECT project_id, description FROM audit_log ORDER BY id").fetchall() == [
        (pid, "Kept"), (None, "[Deleted project #77 Old name] Created project 'Old' for client 'C'"),
        (None, "[Deleted project #77 Old name] Archived project 'Old name'")]
