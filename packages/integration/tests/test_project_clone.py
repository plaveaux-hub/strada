"""
Start a new project from the documents of an existing one (all / one collection / a selection).

Only inputs travel (files, descriptive metadata, collection runs); everything the previous
models produced stays behind, so the new project parses and embeds with its own models.

Runs against the shared integration app (in-memory SQLite) with a temporary upload directory.
"""
import os

import pytest

from core.models import (
    CollectionRun, DocumentPassage, Project, ProjectDocument, User, get_project_upload_dir,
    get_setting, set_setting,
)
from packages.documents.services import project_clone_service as pcs
from packages.settings.services import embedding_service as emb
from packages.settings.services import model_pin_service as pins

XHR = {"X-Requested-With": "XMLHttpRequest"}


@pytest.fixture(autouse=True)
def _upload_dir(tmp_path, db_session, monkeypatch):
    monkeypatch.setattr(emb, "_trigger_warm_up", lambda model_id: None)
    admin = db_session.query(User).filter(User.username == "admin").first()
    before = get_setting(db_session, "paths.document_upload_dir", "")
    set_setting(db_session, "paths.document_upload_dir", str(tmp_path), admin.id)
    db_session.commit()
    yield
    set_setting(db_session, "paths.document_upload_dir", before, admin.id)
    db_session.commit()


@pytest.fixture
def admin(db_session):
    return db_session.query(User).filter(User.username == "admin").first()


def _project(db, admin, name):
    project = Project(name=name, client="ACME", description="", owner_id=admin.id)
    db.add(project)
    db.commit()
    return project


def _doc(db, admin, project, name, *, run=None, order=None, write_file=True, passage=False):
    file_hash = (name.encode().hex() * 8)[:64]
    doc = ProjectDocument(
        project_id=project.id, uploaded_by=admin.id, filename=name, file_type="txt",
        file_size=5, file_hash=file_hash, document_type="strategy", title=f"Title {name}",
        description="desc", version_label="v2", language="fr", status="parsed", passage_count=1,
        metadata_ready=True, corpus_order=order, collection_run_id=run.id if run else None,
        period_label=run.period_label if run else None,
    )
    db.add(doc)
    db.flush()
    if write_file:
        path = os.path.join(get_project_upload_dir(db, project), f"{file_hash[:16]}_{name}")
        with open(path, "w") as fh:
            fh.write("hello")
    if passage:
        db.add(DocumentPassage(document_id=doc.id, content="produced by the old models"))
    db.commit()
    return doc


def _run(db, admin, project, label, *, baseline=False, baseline_run=None):
    run = CollectionRun(
        project_id=project.id, period_label=label, run_type="baseline" if baseline else "incremental",
        is_baseline=baseline, baseline_run_id=baseline_run.id if baseline_run else None,
        status="active", created_by=admin.id,
    )
    db.add(run)
    db.commit()
    return run


@pytest.fixture
def source(db_session, admin):
    project = _project(db_session, admin, "Clone Source")
    q1 = _run(db_session, admin, project, "Baseline 2025", baseline=True)
    q2 = _run(db_session, admin, project, "Q1 2026", baseline_run=q1)
    docs = {
        "a": _doc(db_session, admin, project, "a.txt", run=q1, order=1, passage=True),
        "b": _doc(db_session, admin, project, "b.txt", run=q1, order=2),
        "c": _doc(db_session, admin, project, "c.txt", run=q2, order=3),
        "free": _doc(db_session, admin, project, "free.txt"),
    }
    return {"project": project, "runs": (q1, q2), "docs": docs}


def _target(db, admin, name="Clone Target"):
    return _project(db, admin, name)


def _docs_of(db, project):
    return {d.filename: d for d in db.query(ProjectDocument).filter(ProjectDocument.project_id == project.id)}


# ── Service ───────────────────────────────────────────────────────────────────

class TestCloneDocuments:
    def test_all_copies_files_metadata_and_collections_but_no_results(self, db_session, admin, source):
        target = _target(db_session, admin)
        r = pcs.clone_documents(db_session, source_project_id=source["project"].id, target_project=target,
                                user=admin, scope="all")
        db_session.commit()
        assert (r["copied"], r["skipped_duplicates"], r["missing_files"], r["collections"]) == (4, 0, [], 2)

        docs = _docs_of(db_session, target)
        assert set(docs) == {"a.txt", "b.txt", "c.txt", "free.txt"}
        a = docs["a.txt"]
        assert (a.status, a.passage_count, a.metadata_ready) == ("uploaded", 0, False)
        assert (a.title, a.description, a.version_label, a.language, a.corpus_order) == ("Title a.txt", "desc", "v2", "fr", 1)
        assert a.file_hash == source["docs"]["a"].file_hash
        assert db_session.query(DocumentPassage).join(ProjectDocument).filter(
            ProjectDocument.project_id == target.id).count() == 0           # nothing produced by the old models
        assert docs["free.txt"].collection_run_id is None

        path = os.path.join(get_project_upload_dir(db_session, target), f"{a.file_hash[:16]}_a.txt")
        assert open(path).read() == "hello"

        runs = {r.period_label: r for r in db_session.query(CollectionRun).filter(CollectionRun.project_id == target.id)}
        assert set(runs) == {"Baseline 2025", "Q1 2026"}
        assert runs["Baseline 2025"].is_baseline is True
        assert runs["Q1 2026"].baseline_run_id == runs["Baseline 2025"].id      # link remapped to the new run
        assert docs["a.txt"].collection_run_id == runs["Baseline 2025"].id
        assert docs["c.txt"].period_label == "Q1 2026"

    def test_the_source_project_is_untouched(self, db_session, admin, source):
        target = _target(db_session, admin)
        pcs.clone_documents(db_session, source_project_id=source["project"].id, target_project=target, user=admin)
        db_session.commit()
        db_session.expire_all()
        docs = _docs_of(db_session, source["project"])
        assert docs["a.txt"].status == "parsed" and docs["a.txt"].passage_count == 1
        assert db_session.query(DocumentPassage).filter(DocumentPassage.document_id == docs["a.txt"].id).count() == 1

    def test_one_collection(self, db_session, admin, source):
        target = _target(db_session, admin)
        q1, q2 = source["runs"]
        r = pcs.clone_documents(db_session, source_project_id=source["project"].id, target_project=target,
                                user=admin, scope="collection", collection_id=q1.id)
        db_session.commit()
        assert r["copied"] == 2 and r["collections"] == 1
        assert set(_docs_of(db_session, target)) == {"a.txt", "b.txt"}

    def test_a_collection_whose_baseline_is_left_behind_becomes_the_baseline(self, db_session, admin, source):
        target = _target(db_session, admin)
        q1, q2 = source["runs"]
        pcs.clone_documents(db_session, source_project_id=source["project"].id, target_project=target,
                            user=admin, scope="collection", collection_id=q2.id)
        db_session.commit()
        run = db_session.query(CollectionRun).filter(CollectionRun.project_id == target.id).one()
        assert (run.period_label, run.is_baseline, run.run_type, run.baseline_run_id) == ("Q1 2026", True, "baseline", None)

    def test_selected_documents(self, db_session, admin, source):
        target = _target(db_session, admin)
        ids = [source["docs"]["b"].id, source["docs"]["free"].id]
        r = pcs.clone_documents(db_session, source_project_id=source["project"].id, target_project=target,
                                user=admin, scope="documents", document_ids=ids)
        db_session.commit()
        assert set(_docs_of(db_session, target)) == {"b.txt", "free.txt"}
        assert r["collections"] == 1                                      # only b's collection

    def test_second_copy_skips_duplicates(self, db_session, admin, source):
        target = _target(db_session, admin)
        kw = dict(source_project_id=source["project"].id, target_project=target, user=admin)
        pcs.clone_documents(db_session, **kw)
        db_session.commit()
        again = pcs.clone_documents(db_session, **kw)
        db_session.commit()
        assert (again["copied"], again["skipped_duplicates"]) == (0, 4)
        assert len(_docs_of(db_session, target)) == 4

    def test_a_missing_file_is_reported_not_fatal(self, db_session, admin, source):
        _doc(db_session, admin, source["project"], "gone.txt", write_file=False)
        target = _target(db_session, admin)
        r = pcs.clone_documents(db_session, source_project_id=source["project"].id, target_project=target, user=admin)
        db_session.commit()
        assert r["copied"] == 4 and r["missing_files"] == ["gone.txt"]
        assert "gone.txt" not in _docs_of(db_session, target)

    def test_invalid_requests(self, db_session, admin, source):
        target = _target(db_session, admin)
        kw = dict(source_project_id=source["project"].id, target_project=target, user=admin)
        with pytest.raises(ValueError):
            pcs.clone_documents(db_session, scope="collection", **kw)
        with pytest.raises(ValueError):
            pcs.clone_documents(db_session, scope="documents", document_ids=[], **kw)
        with pytest.raises(ValueError):
            pcs.clone_documents(db_session, scope="everything", **kw)
        with pytest.raises(ValueError):
            pcs.clone_documents(db_session, source_project_id=target.id, target_project=target, user=admin)
        with pytest.raises(LookupError):
            pcs.clone_documents(db_session, source_project_id=987654, target_project=target, user=admin)
        assert pcs.clone_documents(db_session, scope="none", **kw)["copied"] == 0

    def test_list_sources(self, db_session, source):
        d = pcs.list_sources(db_session, source["project"].id)
        assert {c["label"]: c["document_count"] for c in d["collections"]} == {"Baseline 2025": 2, "Q1 2026": 1}
        assert d["unassigned_count"] == 1 and len(d["documents"]) == 4
        assert all(doc["available"] for doc in d["documents"])


# ── The point of it all: other models on the same material ───────────────────

class TestNewModelsOnTheSameMaterial:
    def test_the_new_project_gets_todays_defaults_while_the_source_keeps_its_pin(self, db_session, admin, source):
        before = emb.get_active_model_id(db_session)
        try:
            emb.set_active_model_id(db_session, model_id="paraphrase-multilingual-mpnet-base-v2", warm_up=False)
            old_pin = pins.ensure_pin(db_session, source["project"].id)            # has passages → binding
            emb.set_active_model_id(db_session, model_id="BAAI/bge-m3", warm_up=False)
            db_session.commit()

            target = _target(db_session, admin)
            pcs.clone_documents(db_session, source_project_id=source["project"].id, target_project=target, user=admin)
            db_session.commit()
            new_pin = pins.ensure_pin(db_session, target.id)

            assert old_pin["embedding_model"] == "paraphrase-multilingual-mpnet-base-v2"
            assert pins.get_pin(db_session, source["project"].id)["embedding_model"] == old_pin["embedding_model"]
            assert new_pin["embedding_model"] == "BAAI/bge-m3"
        finally:
            emb.set_active_model_id(db_session, model_id=before, warm_up=False)
            pins.delete_pin(db_session, source["project"].id)
            db_session.commit()


class TestSelectionScope:
    def _clone(self, db, admin, source, **kw):
        target = _target(db, admin, kw.pop("name", "Sel Target"))
        r = pcs.clone_documents(db, source_project_id=source["project"].id, target_project=target,
                                user=admin, scope="selection", **kw)
        db.commit()
        return target, r

    def test_several_collections(self, db_session, admin, source):
        q1, q2 = source["runs"]
        target, r = self._clone(db_session, admin, source, collection_ids=[q1.id, q2.id])
        assert (r["copied"], r["collections"]) == (3, 2)
        assert set(_docs_of(db_session, target)) == {"a.txt", "b.txt", "c.txt"}

    def test_collection_plus_a_loose_document(self, db_session, admin, source):
        q1, _ = source["runs"]
        target, r = self._clone(db_session, admin, source, collection_ids=[q1.id],
                                document_ids=[source["docs"]["free"].id])
        assert set(_docs_of(db_session, target)) == {"a.txt", "b.txt", "free.txt"}
        assert r["collections"] == 1

    def test_a_single_document_brings_only_itself_and_its_collection(self, db_session, admin, source):
        target, r = self._clone(db_session, admin, source, document_ids=[source["docs"]["b"].id])
        assert set(_docs_of(db_session, target)) == {"b.txt"}
        assert r["collections"] == 1
        run = db_session.query(CollectionRun).filter(CollectionRun.project_id == target.id).one()
        assert run.period_label == "Baseline 2025"

    def test_an_empty_collection_can_be_copied(self, db_session, admin, source):
        empty = _run(db_session, admin, source["project"], "Empty period", baseline=True)
        target, r = self._clone(db_session, admin, source, collection_ids=[empty.id])
        assert (r["copied"], r["collections"]) == (0, 1)

    def test_an_incremental_run_without_its_baseline_becomes_a_baseline(self, db_session, admin, source):
        _, q2 = source["runs"]
        target, _ = self._clone(db_session, admin, source, collection_ids=[q2.id])
        run = db_session.query(CollectionRun).filter(CollectionRun.project_id == target.id).one()
        assert run.is_baseline and run.baseline_run_id is None

    def test_overlap_is_not_duplicated(self, db_session, admin, source):
        q1, _ = source["runs"]
        target, r = self._clone(db_session, admin, source, collection_ids=[q1.id],
                                document_ids=[source["docs"]["a"].id])
        assert r["copied"] == 2

    def test_empty_selection_is_refused(self, db_session, admin, source):
        with pytest.raises(ValueError):
            self._clone(db_session, admin, source)

    def test_foreign_ids_are_refused(self, db_session, admin, source):
        other = _project(db_session, admin, "Other")
        foreign_run = _run(db_session, admin, other, "Foreign", baseline=True)
        foreign_doc = _doc(db_session, admin, other, "foreign.txt")
        with pytest.raises(ValueError):
            self._clone(db_session, admin, source, collection_ids=[foreign_run.id])
        with pytest.raises(ValueError):
            self._clone(db_session, admin, source, document_ids=[foreign_doc.id])


# ── Routes / wizard ───────────────────────────────────────────────────────────

def _new(auth_client, name, **extra):
    data = {"name": name, "client": "ACME", "description": "", "version_label": "v1"}
    data.update(extra)
    return auth_client.post("/projects/new", data=data, follow_redirects=False)


class TestWizardRoutes:
    def test_create_with_all_documents(self, auth_client, db_session, source):
        r = _new(auth_client, "Wizard All", source_project_id=str(source["project"].id), clone_scope="all")
        assert r.status_code == 303
        project = db_session.query(Project).filter(Project.name == "Wizard All").one()
        assert r.headers["location"].startswith(f"/projects/{project.id}/documents?msg=cloned&count=4")
        assert len(_docs_of(db_session, project)) == 4
        assert db_session.query(CollectionRun).filter(CollectionRun.project_id == project.id).count() == 2

    def test_create_with_one_collection(self, auth_client, db_session, source):
        q1, _ = source["runs"]
        r = _new(auth_client, "Wizard Coll", source_project_id=str(source["project"].id),
                 clone_scope="collection", source_collection_id=str(q1.id))
        assert r.status_code == 303 and "count=2" in r.headers["location"]

    def test_create_with_selected_documents(self, auth_client, db_session, source):
        ids = f"{source['docs']['a'].id},{source['docs']['c'].id}"
        r = _new(auth_client, "Wizard Pick", source_project_id=str(source["project"].id),
                 clone_scope="documents", source_document_ids=ids)
        assert r.status_code == 303 and "count=2" in r.headers["location"]
        project = db_session.query(Project).filter(Project.name == "Wizard Pick").one()
        assert set(_docs_of(db_session, project)) == {"a.txt", "c.txt"}

    def test_create_with_a_selection(self, auth_client, db_session, source):
        q1, _ = source["runs"]
        r = _new(auth_client, "Wizard Selection", source_project_id=str(source["project"].id),
                 clone_scope="selection", source_collection_ids=str(q1.id),
                 source_document_ids=str(source["docs"]["free"].id))
        assert r.status_code == 303 and "count=3" in r.headers["location"]
        project = db_session.query(Project).filter(Project.name == "Wizard Selection").one()
        assert set(_docs_of(db_session, project)) == {"a.txt", "b.txt", "free.txt"}

    def test_an_empty_selection_creates_nothing(self, auth_client, db_session, source):
        r = _new(auth_client, "Wizard EmptySel", source_project_id=str(source["project"].id),
                 clone_scope="selection")
        assert r.status_code == 303 and "error=clone" in r.headers["location"]
        db_session.expire_all()
        assert db_session.query(Project).filter(Project.name == "Wizard EmptySel").count() == 0

    def test_wizard_page_has_the_transfer_lists(self, auth_client, source):
        html = auth_client.get(f"/projects/new?from={source['project'].id}").text
        for needle in ('id="tx-left"', 'id="tx-right"', '"txMove",[true]', '"txBack",[true]',
                       'name="source_collection_ids"', 'name="source_document_ids"', 'name="clone_scope"'):
            assert needle in html

    def test_clone_sources_exposes_baselines(self, auth_client, source):
        d = auth_client.get(f"/projects/{source['project'].id}/clone-sources", headers=XHR).json()
        q1, q2 = source["runs"]
        by_id = {c["id"]: c for c in d["collections"]}
        assert by_id[q2.id]["baseline_run_id"] == q1.id and by_id[q1.id]["is_baseline"] is True

    def test_without_a_source_the_wizard_behaves_as_before(self, auth_client, db_session):
        r = _new(auth_client, "Wizard Empty")
        project = db_session.query(Project).filter(Project.name == "Wizard Empty").one()
        assert r.status_code == 303 and r.headers["location"] == f"/projects/{project.id}"
        assert _docs_of(db_session, project) == {}

    def test_a_bad_selection_creates_nothing(self, auth_client, db_session, source):
        r = _new(auth_client, "Wizard Broken", source_project_id=str(source["project"].id),
                 clone_scope="documents", source_document_ids="")
        assert r.status_code == 303 and "error=clone" in r.headers["location"]
        db_session.expire_all()
        assert db_session.query(Project).filter(Project.name == "Wizard Broken").count() == 0

    def test_a_missing_source_creates_nothing(self, auth_client, db_session):
        r = _new(auth_client, "Wizard NoSource", clone_scope="all", source_project_id="")
        assert r.status_code == 303 and "error=source" in r.headers["location"]
        assert db_session.query(Project).filter(Project.name == "Wizard NoSource").count() == 0

    def test_clone_sources_endpoint(self, auth_client, source):
        d = auth_client.get(f"/projects/{source['project'].id}/clone-sources", headers=XHR).json()
        assert d["ok"] is True and len(d["collections"]) == 2 and len(d["documents"]) == 4

    def test_clone_sources_requires_login(self, client, source):
        client.cookies.clear()
        r = client.get(f"/projects/{source['project'].id}/clone-sources", follow_redirects=False)
        assert r.status_code in (302, 303, 401, 403)

    def test_wizard_page_offers_the_source_and_announces_the_defaults(self, auth_client, source):
        html = auth_client.get(f"/projects/new?from={source['project'].id}").text
        assert "Start from existing material" in html and "Clone Source" in html
        assert "cannot be changed afterwards" in html

    def test_library_links_to_the_wizard(self, auth_client, source):
        html = auth_client.get(f"/projects/{source['project'].id}/documents").text
        assert f"/projects/new?from={source['project'].id}" in html

    def test_library_reports_the_copy(self, auth_client, source):
        html = auth_client.get(f"/projects/{source['project'].id}/documents?msg=cloned&count=3&dup=1&missing=2").text
        assert "copied from the source project" in html and "duplicate(s) skipped" in html
