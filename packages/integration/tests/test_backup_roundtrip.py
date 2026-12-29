"""Backup / restore round trip (REC-01 of the ISO 25010 audit, 28 Nov 2026).

A project restored on the same instance must be a self-contained copy: same row counts, and
every reference — foreign keys, string ids, JSON id lists — pointing at rows of the copy, never
at the source project.
"""
import io
import json
import zipfile

import pytest

pytestmark = pytest.mark.slow
from sqlalchemy import inspect, text

from core.models import (DCRELink, Project, ProjectEdge, ProjectNode, REEffect, REPlan, Signal,
                         ProjectDocument, User)


def _rename(zip_bytes: bytes, name: str) -> bytes:
    zin = zipfile.ZipFile(io.BytesIO(zip_bytes))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as zf:
        for n in zin.namelist():
            raw = zin.read(n)
            if n == "project.json":
                d = json.loads(raw)
                d["project"]["name"] = name
                raw = json.dumps(d)
            zf.writestr(n, raw)
    return out.getvalue()


@pytest.fixture(autouse=True)
def _keyword_file_in_tmp(tmp_path, monkeypatch):
    """Restores must never touch the repository's data/anchor_keywords.yaml."""
    from core.pipeline import vocab_loader
    f = tmp_path / "anchor_keywords.yaml"
    f.write_text("instance: true\n")
    monkeypatch.setattr(vocab_loader, "get_yaml_path", lambda: str(f))


@pytest.fixture
def source(client, db_session):
    from packages.matrices.services.roadmap_demo_seed import seed
    pid = seed(db_session, name="Round trip source", owner="admin")
    nodes = db_session.query(ProjectNode).filter(ProjectNode.project_id == pid).all()
    re_ids = [n.id for n in nodes if n.level == "realization"]
    # string and JSON references the demo does not create
    from core.models import AnalysisRun
    admin = db_session.query(User).filter(User.username == "admin").first()
    doc = ProjectDocument(project_id=pid, uploaded_by=admin.id, filename="a.txt", file_type="txt", file_size=1,
                          file_hash="h" * 16, title="A", status="uploaded")
    run = AnalysisRun(project_id=pid, launched_by=admin.id, run_number=1, status="completed", document_ids="[]")
    db_session.add_all([doc, run])
    db_session.flush()
    run.document_ids = json.dumps([doc.id])
    db_session.add(ProjectEdge(project_id=pid, source_type="project_node", source_id=str(re_ids[0]),
                               target_type="dom_node", target_id="BUILD.L2.1", matrix_type="dc_re"))
    db_session.add(Signal(project_id=pid, analysis_run_id=run.id, description="s", existing_node_id=str(re_ids[1]),
                          existing_node_type="project_node", source_document_ids=json.dumps([doc.id])))
    db_session.commit()
    return pid


def test_restore_is_a_self_contained_copy(client, db_session, source):
    from packages.core.services.backup_service import export_project, restore_project
    admin = db_session.query(User).filter(User.username == "admin").first()
    zip_bytes, _ = export_project(db_session, source, include_files=False)
    res = restore_project(db_session, _rename(zip_bytes, "Round trip copy"), restore_files=False,
                          owner_id=admin.id)
    assert res["ok"], res["warnings"]
    new = res["project_id"]
    assert new != source

    def count(model, pid):
        return db_session.query(model).filter(model.project_id == pid).count()
    for model in (ProjectNode, ProjectEdge, DCRELink, REPlan, REEffect, Signal):
        assert count(model, new) == count(model, source), (model.__name__, res["warnings"][:8])

    new_nodes = {n.id for n in db_session.query(ProjectNode).filter(ProjectNode.project_id == new)}
    old_nodes = {n.id for n in db_session.query(ProjectNode).filter(ProjectNode.project_id == source)}
    assert not new_nodes & old_nodes
    for l in db_session.query(DCRELink).filter(DCRELink.project_id == new):
        assert l.re_node_id in new_nodes
    for p in db_session.query(REPlan).filter(REPlan.project_id == new):
        assert p.re_node_id in new_nodes
    for e in db_session.query(REEffect).filter(REEffect.project_id == new):
        assert e.re_node_id in new_nodes
    for n in db_session.query(ProjectNode).filter(ProjectNode.project_id == new, ProjectNode.parent_id.isnot(None)):
        assert n.parent_id in new_nodes
    for e in db_session.query(ProjectEdge).filter(ProjectEdge.project_id == new, ProjectEdge.source_type == "project_node"):
        assert int(e.source_id) in new_nodes
    new_docs = {d.id for d in db_session.query(ProjectDocument).filter(ProjectDocument.project_id == new)}
    sig = db_session.query(Signal).filter(Signal.project_id == new).one()
    assert int(sig.existing_node_id) in new_nodes
    assert set(json.loads(sig.source_document_ids)) <= new_docs
    from core.models import AnalysisRun
    new_run = db_session.query(AnalysisRun).filter(AnalysisRun.project_id == new).one()
    assert sig.analysis_run_id == new_run.id and set(json.loads(new_run.document_ids)) <= new_docs

    # every foreign key of every project-owned row points inside the copy
    from packages.core.services.backup_service import _Schema, _collect
    schema = _Schema(db_session)
    copy_rows = _collect(db_session, schema, new)
    copy_ids = {t: {r["id"] for r in rows if "id" in r} for t, rows in copy_rows.items()}
    source_ids = {t: {r["id"] for r in rows if "id" in r} for t, rows in _collect(db_session, schema, source).items()}
    for t in schema.order:
        for col, ref in schema.fks(t).items():
            if ref not in schema.owned:
                continue
            for r in copy_rows.get(t.name, []):
                if r.get(col) is not None:
                    assert r[col] not in source_ids.get(ref, set()) or r[col] in copy_ids.get(ref, set()), (t.name, col)


def test_glossary_is_merged_not_duplicated(client, db_session, source):
    from core.models import GlossaryTerm
    from packages.core.services.backup_service import export_project, restore_project
    db_session.add(GlossaryTerm(term="Roundtrip term", domain="Test", status="draft"))
    db_session.commit()
    before = db_session.query(GlossaryTerm).count()
    zip_bytes, _ = export_project(db_session, source, include_files=False)
    restore_project(db_session, _rename(zip_bytes, "Glossary copy"), restore_files=False)
    assert db_session.query(GlossaryTerm).count() == before


def test_overwrite_replaces_without_leftovers(client, db_session, source):
    from packages.core.services.backup_service import export_project, restore_project
    zip_bytes, _ = export_project(db_session, source, include_files=False)
    first = restore_project(db_session, _rename(zip_bytes, "Overwrite copy"), restore_files=False)
    again = restore_project(db_session, _rename(zip_bytes, "Overwrite copy"), restore_files=False, mode="overwrite")
    assert again["project_id"] == first["project_id"]
    assert (db_session.query(ProjectNode).filter(ProjectNode.project_id == first["project_id"]).count()
            == db_session.query(ProjectNode).filter(ProjectNode.project_id == source).count())


def test_keyword_file_of_the_instance_is_kept(client, db_session, source, tmp_path, monkeypatch):
    from core.pipeline import vocab_loader
    from packages.core.services.backup_service import export_project, restore_project
    target = tmp_path / "anchor_keywords.yaml"
    target.write_text("instance: true\n")
    monkeypatch.setattr(vocab_loader, "get_yaml_path", lambda: str(target))
    zip_bytes, _ = export_project(db_session, source, include_files=False)
    zin = zipfile.ZipFile(io.BytesIO(zip_bytes))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as zf:
        for n in zin.namelist():
            zf.writestr(n, zin.read(n) if n != "project.json" else
                        json.dumps({"project": {"name": "Keyword copy"}}))
        zf.writestr("anchor_keywords.yaml", "backup: true\n")
    res = restore_project(db_session, out.getvalue(), restore_files=False)
    assert target.read_text() == "instance: true\n"
    assert any("anchor_keywords.from_backup.yaml" in w for w in res["warnings"])


def test_project_delete_leaves_no_orphans(client, db_session, source):
    from core.models import Project
    from packages.core.services.backup_service import _Schema, _collect
    from packages.projects.services.project_service import delete_project
    schema = _Schema(db_session, include_runtime=True)
    assert sum(len(r) for r in _collect(db_session, schema, source).values()) > 100
    delete_project(db_session, db_session.get(Project, source))
    left = {t: len(r) for t, r in _collect(db_session, schema, source).items() if r}
    assert not left, left


def test_calibration_logs_follow_the_project(client, db_session, source):
    """The logs created by a migration without a model travel too, their references rewritten (REC-02)."""
    from packages.core.services.backup_service import UNMODELLED_TABLES, export_project, restore_project
    signal = db_session.query(Signal).filter(Signal.project_id == source).first()
    edge = db_session.query(ProjectNode.id).filter(ProjectNode.project_id == source).first()[0]
    db_session.execute(text(
        "CREATE TABLE IF NOT EXISTS signal_calibration_log (id INTEGER PRIMARY KEY, signal_id INTEGER NOT NULL "
        "REFERENCES signals(id), project_id INTEGER NOT NULL REFERENCES projects(id), decision TEXT NOT NULL)"))
    db_session.execute(text(
        "CREATE TABLE IF NOT EXISTS matrix_ai_calibration_log (id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL "
        "REFERENCES projects(id), matrix_key TEXT NOT NULL, source_id TEXT NOT NULL, target_id TEXT NOT NULL, "
        "ai_confidence TEXT NOT NULL DEFAULT 'high', analyst_action TEXT NOT NULL DEFAULT 'accept')"))
    db_session.execute(text("INSERT INTO signal_calibration_log (signal_id, project_id, decision) "
                            "VALUES (:s, :p, 'validated')"), {"s": signal.id, "p": source})
    db_session.execute(text("INSERT INTO matrix_ai_calibration_log (project_id, matrix_key, source_id, target_id, "
                            "ai_confidence, analyst_action) VALUES (:p, 'bp_dc', :n, 'BUILD.L2.1', 'high', 'accept')"),
                       {"p": source, "n": str(edge)})
    db_session.commit()
    assert {"signal_calibration_log", "matrix_ai_calibration_log"} <= set(UNMODELLED_TABLES)

    raw, _ = export_project(db_session, source, include_files=False)
    res = restore_project(db_session, _rename(raw, "With its logs"), owner_id=1)
    pid = res["project_id"]
    assert not [w for w in res["warnings"] if "calibration" in w]
    owner = db_session.execute(text(
        "SELECT s.project_id FROM signal_calibration_log l JOIN signals s ON s.id = l.signal_id "
        "WHERE l.project_id = :p"), {"p": pid}).fetchall()
    assert [r[0] for r in owner] == [pid]
    node, dc = db_session.execute(text("SELECT source_id, target_id FROM matrix_ai_calibration_log "
                                       "WHERE project_id = :p"), {"p": pid}).fetchone()
    assert db_session.get(ProjectNode, int(node)).project_id == pid and dc == "BUILD.L2.1"


def test_every_table_comes_after_the_ones_it_requires(client, db_session):
    from packages.core.services.backup_service import _Schema
    order = _Schema(db_session).order
    place = {t.name: i for i, t in enumerate(order)}
    late = [(t.name, fk.column.table.name) for t in order if t.name in place for c in t.c if not c.nullable
            for fk in c.foreign_keys if t.metadata.tables.get(fk.target_fullname.split(".")[-2]) is not None
            and place.get(fk.target_fullname.split(".")[-2], -1) > place[t.name]]
    assert late == []


def test_the_consequences_of_a_decision_and_their_drifts_are_restored(client, db_session, source):
    from core.models import ConsequenceProjection, DecisionCase, DriftEvent
    from packages.core.services.backup_service import export_project, restore_project
    case = DecisionCase(project_id=source, title="Signed", status="monitoring", created_by=1)
    db_session.add(case)
    db_session.flush()
    proj = ConsequenceProjection(case_id=case.id, is_active=True, created_by=1)
    db_session.add(proj)
    db_session.flush()
    db_session.add(DriftEvent(projection_id=proj.id, case_id=case.id, drift_type="execution"))
    db_session.commit()
    raw, _ = export_project(db_session, source, include_files=False)
    res = restore_project(db_session, _rename(raw, "With its consequences"), owner_id=1)
    copy = db_session.query(DecisionCase).filter_by(project_id=res["project_id"], title="Signed").one()
    kept = db_session.query(ConsequenceProjection).filter_by(case_id=copy.id).one()
    assert kept.id != proj.id and db_session.query(DriftEvent).filter_by(projection_id=kept.id, case_id=copy.id).count() == 1


def test_overwrite_with_a_fully_linked_decision(client, db_session, source):
    """Validation, option, lever, projection, drift and task point at each other through tables without a project_id:
    the overwrite deleted the validations while a projection still pointed at them (FOREIGN KEY constraint failed)."""
    from core.models import (ConsequenceProjection, DecisionCase, DecisionOption, DriftEvent, ExecutionTask,
                             OptionLeverAction, ValidationRecord)
    from packages.core.services.backup_service import export_project, restore_project

    def add(row):
        db_session.add(row)
        db_session.flush()
        return row
    case = add(DecisionCase(project_id=source, title="Linked", status="monitoring", created_by=1))
    option = add(DecisionOption(case_id=case.id, title="Option", created_by=1))
    action = add(OptionLeverAction(option_id=option.id, lever_name="people", action_label="Hire"))
    record = add(ValidationRecord(case_id=case.id, selected_option_id=option.id, authority_level="CDO",
                                  action="approved", reason="Agreed"))
    proj = add(ConsequenceProjection(case_id=case.id, validation_record_id=record.id, is_active=True, created_by=1))
    drift = add(DriftEvent(projection_id=proj.id, case_id=case.id, drift_type="execution"))
    task = add(ExecutionTask(case_id=case.id, title="Task", option_id=option.id, option_lever_action_id=action.id,
                             drift_event_id=drift.id))
    case.downstream_action_id = task.id
    db_session.commit()

    raw = _rename(export_project(db_session, source, include_files=False)[0], "Linked copy")
    db_session.execute(text("PRAGMA foreign_keys = ON"))
    assert db_session.execute(text("PRAGMA foreign_keys")).scalar() == 1
    first = restore_project(db_session, raw, restore_files=False, owner_id=1)
    again = restore_project(db_session, raw, restore_files=False, owner_id=1, mode="overwrite")
    assert again["project_id"] == first["project_id"]
    db_session.expire_all()
    copy = db_session.query(DecisionCase).filter_by(project_id=again["project_id"], title="Linked").one()
    kept = db_session.query(ExecutionTask).filter_by(case_id=copy.id).one()
    p = db_session.query(ConsequenceProjection).filter_by(case_id=copy.id).one()
    v = db_session.query(ValidationRecord).filter_by(case_id=copy.id).one()
    o = db_session.query(DecisionOption).filter_by(case_id=copy.id).one()
    assert copy.downstream_action_id == kept.id and p.validation_record_id == v.id
    assert v.selected_option_id == o.id == kept.option_id
    assert db_session.get(OptionLeverAction, kept.option_lever_action_id).option_id == o.id
    assert db_session.get(DriftEvent, kept.drift_event_id).projection_id == p.id
    # the source project keeps its own links
    assert db_session.get(ExecutionTask, task.id).option_id == option.id
    assert db_session.get(ConsequenceProjection, proj.id).validation_record_id == record.id


def test_rows_of_a_native_capability_are_restored(client, db_session, source):
    """These tables accept an anchor or a native capability, never neither: the native has to come first."""
    from core.models import DCNative, DCRELink, DCStateIndicator, ProjectNode
    from packages.core.services.backup_service import export_project, restore_project
    native = DCNative(project_id=source, name="Sensor quality")
    realization = ProjectNode(project_id=source, level="realization", name="Sensors", status="validated")
    db_session.add_all([native, realization])
    db_session.commit()
    db_session.add_all([DCRELink(project_id=source, native_id=native.id, re_node_id=realization.id, dc_action="evolution"),
                        DCStateIndicator(project_id=source, native_id=native.id, dimension="ppsd", ppsd_sub="people",
                                         current_level="basic")])
    db_session.commit()
    raw = _rename(export_project(db_session, source, include_files=False)[0], "Native copy")
    res = restore_project(db_session, raw, restore_files=False, owner_id=1)
    copy = db_session.query(DCNative).filter_by(project_id=res["project_id"], name="Sensor quality").one()
    assert not [w for w in res["warnings"] if "not restored" in w]
    for model in (DCRELink, DCStateIndicator):
        assert db_session.query(model).filter_by(project_id=res["project_id"], native_id=copy.id).count() == 1


def test_the_restore_form_of_the_projects_page_reaches_its_route(client, auth_client):
    """A browser sends the token as a form field, not as a header: the CSRF check read the form before the route, which
    then received no file and answered 422."""
    token = client.cookies.get("csrf_token")
    r = client.post("/projects/import-zip", data={"_csrf_token": token}, files={"file": ("b.zip", b"x", "application/zip")},
                    follow_redirects=False)
    assert r.status_code not in (403, 422)                       # refused for its content, not for a missing file
    r = client.post("/projects/import-zip", data={"_csrf_token": "wrong"}, files={"file": ("b.zip", b"x")})
    assert r.status_code == 403
