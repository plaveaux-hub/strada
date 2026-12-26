"""
Re-parsing replaces a document's passages. Derived rows are rebuilt silently; when results (signals,
proposals, analyst evidence) depend on the passages the user must confirm, and confirming deletes the
dependents in cascade — with no foreign-key error and without flipping the document to "error".
"""
import re

import pytest

from core.models import (
    AnalysisRun, DecisionCase, DocumentPassage, EvidenceLink, GlossaryTerm, Project, ProjectDocument, Signal, SignalRevision,
    TermMention, User,
)
from core.pipeline import classify_service as cs


@pytest.fixture
def admin(db_session):
    return db_session.query(User).filter(User.username == "admin").first()


@pytest.fixture
def doc(db_session, admin):
    project = Project(name="Reparse P", client="ACME", description="", owner_id=admin.id)
    db_session.add(project); db_session.commit()
    d = ProjectDocument(project_id=project.id, uploaded_by=admin.id, filename="r.txt", file_type="txt", file_size=3,
                        file_hash="ab" * 32, document_type="strategy", title="R", status="parsed", passage_count=2)
    db_session.add(d); db_session.flush()
    p1 = DocumentPassage(document_id=d.id, content="one")
    p2 = DocumentPassage(document_id=d.id, content="two")
    db_session.add_all([p1, p2]); db_session.flush()
    p2.attachment_parent_id = p1.id
    db_session.commit()
    return d


def _passages(db, d):
    return db.query(DocumentPassage).filter(DocumentPassage.document_id == d.id).all()


def _evidence(db, passage, source):
    ev = EvidenceLink(passage_id=passage.id, entity_type="dom_capability", entity_id="x", source=source)
    db.add(ev); db.commit()
    return ev


def _signal(db, admin, doc):
    run = AnalysisRun(project_id=doc.project_id, launched_by=admin.id, run_number=1)
    db.add(run); db.flush()
    sig = Signal(analysis_run_id=run.id, project_id=doc.project_id, source_passage_id=_passages(db, doc)[0].id, description="s")
    db.add(sig); db.flush()
    db.add(SignalRevision(signal_id=sig.id, project_id=doc.project_id, revision_type="edit", field_changed="status"))
    db.commit()
    return sig


class TestClearPassages:
    def test_plain_passages_with_attachment_links_are_removed(self, db_session, doc):
        assert cs.clear_passages(db_session, doc.id) == 2
        db_session.commit()
        assert _passages(db_session, doc) == []

    def test_derived_rows_are_rebuilt_without_confirmation(self, db_session, doc):
        p = _passages(db_session, doc)[0]
        pid = p.id
        _evidence(db_session, p, "ai_extracted")
        term = GlossaryTerm(term="t")
        db_session.add(term); db_session.flush()
        db_session.add(TermMention(term_id=term.id, passage_id=pid, match_text="t")); db_session.commit()
        assert cs.reparse_impact(db_session, doc.id)["has_results"] is False
        cs.clear_passages(db_session, doc.id)
        db_session.commit()
        assert db_session.query(EvidenceLink).filter(EvidenceLink.passage_id == pid).count() == 0
        assert db_session.query(TermMention).filter(TermMention.passage_id == pid).count() == 0

    def test_analyst_evidence_needs_confirmation(self, db_session, doc):
        _evidence(db_session, _passages(db_session, doc)[0], "analyst_tagged")
        with pytest.raises(cs.ReparseBlocked) as err:
            cs.clear_passages(db_session, doc.id)
        assert err.value.dependents["analyst_evidence"] == 1
        assert len(_passages(db_session, doc)) == 2                      # nothing deleted

    def test_confirmed_cascade_removes_signals_and_their_dependents(self, db_session, admin, doc):
        sig = _signal(db_session, admin, doc)
        sid = sig.id
        impact = cs.reparse_impact(db_session, doc.id)
        assert impact["blocking"]["signals"] == 1 and impact["deleted"]["signals"] == 1
        assert impact["deleted"]["signal revisions"] == 1
        with pytest.raises(cs.ReparseBlocked):
            cs.clear_passages(db_session, doc.id)
        cs.clear_passages(db_session, doc.id, cascade=True)
        db_session.commit()
        assert _passages(db_session, doc) == []
        assert db_session.query(Signal).filter(Signal.id == sid).count() == 0
        assert db_session.query(SignalRevision).filter(SignalRevision.signal_id == sid).count() == 0

    def test_other_documents_are_untouched(self, db_session, admin, doc):
        other = ProjectDocument(project_id=doc.project_id, uploaded_by=admin.id, filename="o.txt", file_type="txt",
                                file_size=1, file_hash="cd" * 32, document_type="strategy", title="O", status="parsed")
        db_session.add(other); db_session.flush()
        db_session.add(DocumentPassage(document_id=other.id, content="keep")); db_session.commit()
        _signal(db_session, admin, doc)
        cs.clear_passages(db_session, doc.id, cascade=True)
        db_session.commit()
        assert len(_passages(db_session, other)) == 1

    def test_decision_cases_grounded_on_the_signals_are_deleted(self, db_session, admin, doc):
        sig = _signal(db_session, admin, doc)
        case = DecisionCase(project_id=doc.project_id, title="D", signal_id=sig.id)
        db_session.add(case); db_session.commit()
        cid = case.id
        assert cs.reparse_impact(db_session, doc.id)["deleted"]["decision cases"] == 1
        cs.clear_passages(db_session, doc.id, cascade=True)
        db_session.commit()
        assert db_session.query(DecisionCase).filter(DecisionCase.id == cid).count() == 0

    def test_references_added_by_migrations_are_found_in_the_live_schema(self, db_session, admin, doc):
        """A table the ORM does not know about, with a NOT NULL FK to signals and a composite key."""
        from sqlalchemy import text
        sig = _signal(db_session, admin, doc)
        db_session.execute(text("CREATE TABLE zz_ext_a (id INTEGER PRIMARY KEY, signal_id INTEGER NOT NULL REFERENCES signals(id))"))
        db_session.execute(text("CREATE TABLE zz_ext_b (a INTEGER NOT NULL, b INTEGER NOT NULL, signal_id INTEGER NOT NULL "
                                "REFERENCES signals(id), PRIMARY KEY (a, b))"))
        db_session.execute(text("CREATE TABLE zz_ext_c (id INTEGER PRIMARY KEY, a_id INTEGER NOT NULL REFERENCES zz_ext_a(id))"))
        db_session.execute(text("INSERT INTO zz_ext_a (id, signal_id) VALUES (1, :s)"), {"s": sig.id})
        db_session.execute(text("INSERT INTO zz_ext_b (a, b, signal_id) VALUES (1, 1, :s)"), {"s": sig.id})
        db_session.execute(text("INSERT INTO zz_ext_c (id, a_id) VALUES (1, 1)"))
        db_session.commit()
        try:
            impact = cs.reparse_impact(db_session, doc.id)
            assert impact["deleted"]["zz ext a"] == 1 and impact["deleted"]["zz ext c"] == 1
            cs.clear_passages(db_session, doc.id, cascade=True)
            db_session.commit()
            for tbl in ("zz_ext_a", "zz_ext_b", "zz_ext_c"):
                assert db_session.execute(text(f"SELECT COUNT(*) FROM {tbl}")).scalar() == 0
            assert _passages(db_session, doc) == []
        finally:
            db_session.rollback()
            for tbl in ("zz_ext_c", "zz_ext_b", "zz_ext_a"):
                db_session.execute(text(f"DROP TABLE IF EXISTS {tbl}"))
            db_session.commit()

    def test_provenance_links_are_cleared_not_deleted(self, db_session, admin, doc):
        sig = _signal(db_session, admin, doc)
        newer = Signal(analysis_run_id=sig.analysis_run_id, project_id=doc.project_id, description="n",
                       supersedes_signal_id=sig.id)           # a signal from elsewhere pointing at the doomed one
        db_session.add(newer); db_session.commit()
        nid = newer.id
        assert any("supersedes_signal_id" in k for k in cs.reparse_impact(db_session, doc.id)["unlinked"])
        cs.clear_passages(db_session, doc.id, cascade=True)
        db_session.commit()
        survivor = db_session.query(Signal).filter(Signal.id == nid).one()
        assert survivor.supersedes_signal_id is None


class TestReparseRoutes:
    def _post(self, client, doc, **data):
        return client.post(f"/projects/{doc.project_id}/documents/{doc.id}/reparse", data=data, follow_redirects=False)

    def test_without_confirmation_the_user_is_sent_to_the_warning(self, auth_client, db_session, admin, doc):
        _signal(db_session, admin, doc)
        r = self._post(auth_client, doc)
        assert r.status_code == 303 and r.headers["location"].endswith(f"/documents/{doc.id}/reparse-confirm")
        db_session.expire_all()
        fresh = db_session.query(ProjectDocument).get(doc.id)
        assert fresh.status == "parsed" and not fresh.parse_error and len(_passages(db_session, doc)) == 2

    def test_warning_page_lists_the_impact_with_cancel_and_confirm(self, auth_client, db_session, admin, doc):
        _signal(db_session, admin, doc)
        html = auth_client.get(f"/projects/{doc.project_id}/documents/{doc.id}/reparse-confirm").text
        assert "will delete analysis results" in html and "signals" in html and "signal revisions" in html
        assert "Cancel" in html and 'name="confirm"' in html and "Delete these results and re-parse" in html

    def test_warning_page_without_results_redirects(self, auth_client, doc):
        r = auth_client.get(f"/projects/{doc.project_id}/documents/{doc.id}/reparse-confirm", follow_redirects=False)
        assert r.status_code == 303

    def test_confirmation_deletes_in_cascade_then_reparses(self, auth_client, db_session, admin, doc, monkeypatch, tmp_path):
        import core.inference as inf
        from core.models import get_setting, set_setting
        sig = _signal(db_session, admin, doc); sid = sig.id
        seen = {}
        def fake_triage(db, doc, filepath, api_key=None, cascade_results=False):
            seen["cascade"] = cascade_results
            cs.clear_passages(db, doc.id, cascade=cascade_results)
            db.add(DocumentPassage(document_id=doc.id, content="fresh"))
            return {"passages_created": 1}
        monkeypatch.setattr(inf, "triage_document", fake_triage)
        before = get_setting(db_session, "paths.document_upload_dir", "")
        set_setting(db_session, "paths.document_upload_dir", str(tmp_path), admin.id); db_session.commit()
        try:
            from core.models import get_project_upload_dir
            project = db_session.query(Project).get(doc.project_id)
            import os
            with open(os.path.join(get_project_upload_dir(db_session, project), f"{doc.file_hash[:16]}_{doc.filename}"), "w") as fh:
                fh.write("x")
            r = self._post(auth_client, doc, confirm="1")
        finally:
            set_setting(db_session, "paths.document_upload_dir", before, admin.id); db_session.commit()
        assert r.status_code == 303 and "reparse-confirm" not in r.headers["location"]
        assert seen["cascade"] is True
        db_session.expire_all()
        assert db_session.query(Signal).filter(Signal.id == sid).count() == 0
        assert [p.content for p in _passages(db_session, doc)] == ["fresh"]

    def test_service_wrapper_leaves_the_document_untouched_when_unconfirmed(self, db_session, doc, monkeypatch, tmp_path):
        from packages.documents.services import triage_service as ts
        _evidence(db_session, _passages(db_session, doc)[0], "analyst_tagged")
        monkeypatch.setattr(ts, "triage_document", lambda *a, **k: cs.clear_passages(db_session, doc.id))
        base = tmp_path / str(doc.project_id); base.mkdir()
        (base / f"{doc.file_hash[:16]}_{doc.filename}").write_text("x")
        out = ts.reparse_document(db_session, doc_id=doc.id, project_id=doc.project_id, upload_dir=str(tmp_path), api_key="")
        assert out.get("reparse_blocked") is True and out["impact"]["has_results"]
        assert db_session.query(ProjectDocument).get(doc.id).status == "parsed"


class TestReparseDetails:
    def test_details_describe_what_the_analyst_did(self, db_session, admin, doc):
        from packages.documents.services.reparse_details_service import reparse_details
        sig = _signal(db_session, admin, doc)
        sig.status, sig.intensity, sig.reviewed_by, sig.analyst_note = "validated", "strong", "A. Analyst", "Checked with the CDO"
        from core.models import DOMNode
        row = db_session.query(DOMNode.id).filter(DOMNode.level == "l2_capability").order_by(DOMNode.id).first()
        dc = row[0] if row else "DC-01"          # with the taxonomy loaded, an anchor must be one of its capabilities
        sig.raw_excerpt, sig.dc_anchor_id = "We will migrate the CRM in 2027", dc          # a real DOM capability
        plain = Signal(analysis_run_id=sig.analysis_run_id, project_id=doc.project_id, description="untouched",
                       source_passage_id=sig.source_passage_id)
        db_session.add(plain)
        db_session.add(DecisionCase(project_id=doc.project_id, title="Migrate CRM", signal_id=sig.id, status="qualified"))
        _evidence(db_session, _passages(db_session, doc)[1], "analyst_tagged")
        db_session.commit()
        d = reparse_details(db_session, doc.id)
        assert d["summary"]["signals"] == 2 and d["summary"]["signals_with_human_work"] == 1
        first = d["signals"][0]
        assert first["id"] == sig.id                                         # human work listed first
        assert any("validated by A. Analyst" in w for w in first["human_work"])
        assert "intensity: strong" in first["human_work"] and "analyst note" in first["human_work"]
        assert first["excerpt"].startswith("We will migrate") and first["dc_anchor"] == dc and first["decision_cases"] == 1
        assert d["decision_cases"][0]["title"] == "Migrate CRM" and "status: qualified" in d["decision_cases"][0]["human_work"]
        assert len(d["analyst_evidence"]) == 1 and d["passages"]

    def test_empty_document(self, db_session, admin):
        from packages.documents.services.reparse_details_service import reparse_details
        project = Project(name="E", client="A", description="", owner_id=admin.id)
        db_session.add(project); db_session.commit()
        e = ProjectDocument(project_id=project.id, uploaded_by=admin.id, filename="e.txt", file_type="txt", file_size=1,
                            file_hash="ef" * 32, document_type="strategy", title="E", status="parsed")
        db_session.add(e); db_session.commit()
        assert reparse_details(db_session, e.id)["signals"] == []

    def test_the_warning_page_shows_the_detail_table(self, auth_client, db_session, admin, doc):
        sig = _signal(db_session, admin, doc)
        sig.status, sig.reviewed_by, sig.description = "validated", "A. Analyst", "CRM migration slips to 2027"
        db_session.commit()
        html = auth_client.get(f"/projects/{doc.project_id}/documents/{doc.id}/reparse-confirm").text
        for needle in ("CRM migration slips to 2027", "validated by A. Analyst", "with analyst work", "rp-only-human", "Cancel"):
            assert needle in html

    def test_rows_are_capped(self, db_session, admin, doc):
        from packages.documents.services.reparse_details_service import reparse_details
        first = _signal(db_session, admin, doc)
        for i in range(5):
            db_session.add(Signal(analysis_run_id=first.analysis_run_id, project_id=doc.project_id,
                                  source_passage_id=first.source_passage_id, description=f"s{i}"))
        db_session.commit()
        d = reparse_details(db_session, doc.id, limit=3)
        assert len(d["signals"]) == 3 and d["truncated"]["signals"] == 3


# ── Annotations are kept; a confirmed re-parse is archived first ──────────────

def _annotation(db, admin, project_id, object_type, object_id, body="Important remark"):
    from core.models import WorkAnnotation
    a = WorkAnnotation(project_id=project_id, object_type=object_type, object_id=str(object_id), annotation_type="comment",
                       body=body, author_id=admin.id, resolved=False, llm_eligible=True)
    db.add(a); db.commit()
    return a


class TestAnnotationsAreKept:
    def test_annotations_on_deleted_objects_move_to_the_document(self, db_session, admin, doc):
        from core.models import WorkAnnotation
        sig = _signal(db_session, admin, doc)
        passage = _passages(db_session, doc)[0]
        on_sig = _annotation(db_session, admin, doc.project_id, "signal", sig.id, "About the signal")
        on_pas = _annotation(db_session, admin, doc.project_id, "passage", passage.id, "About the passage")
        reply = _annotation(db_session, admin, doc.project_id, "signal", sig.id, "A reply")
        reply.parent_id = on_sig.id; db_session.commit()
        elsewhere = _annotation(db_session, admin, doc.project_id, "dc_anchor", "DC-01", "Unrelated")
        cs.clear_passages(db_session, doc.id, cascade=True)
        db_session.commit()
        db_session.expire_all()
        for a in (on_sig, on_pas, reply):
            fresh = db_session.query(WorkAnnotation).get(a.id)
            assert (fresh.object_type, fresh.object_id) == ("document", str(doc.id))
            assert fresh.stale is True and "re-parsed" in fresh.object_label and fresh.body == a.body
        assert "signal #" in db_session.query(WorkAnnotation).get(on_sig.id).object_label
        assert "passage #" in db_session.query(WorkAnnotation).get(on_pas.id).object_label
        assert db_session.query(WorkAnnotation).get(elsewhere.id).object_type == "dc_anchor"     # untouched

    def test_passage_annotations_are_kept_even_without_results_to_confirm(self, db_session, admin, doc):
        from core.models import WorkAnnotation
        a = _annotation(db_session, admin, doc.project_id, "passage", _passages(db_session, doc)[0].id)
        cs.clear_passages(db_session, doc.id)                                  # quiet path, no cascade needed
        db_session.commit(); db_session.expire_all()
        assert db_session.query(WorkAnnotation).get(a.id).object_type == "document"


class TestArchive:
    def _archive(self, db, admin, doc, tmp_path, monkeypatch):
        from core.models import get_setting, set_setting
        from packages.documents.services import reparse_archive_service as ras
        before = get_setting(db, "paths.document_upload_dir", "")
        set_setting(db, "paths.document_upload_dir", str(tmp_path), admin.id); db.commit()
        project = db.query(Project).get(doc.project_id)
        try:
            return ras.create_archive(db, doc=doc, project=project, user=admin, strada_version="test"), ras
        finally:
            set_setting(db, "paths.document_upload_dir", before, admin.id); db.commit()

    def test_archive_holds_the_report_the_full_data_and_the_annotation_moves(self, db_session, admin, doc, tmp_path, monkeypatch):
        import json, zipfile
        sig = _signal(db_session, admin, doc)
        sig.status, sig.reviewed_by, sig.description = "validated", "A. Analyst", "CRM migration slips to 2027"
        db_session.add(DecisionCase(project_id=doc.project_id, title="Migrate CRM", signal_id=sig.id, status="qualified"))
        ann = _annotation(db_session, admin, doc.project_id, "signal", sig.id, "Discussed in steering committee")
        db_session.commit()
        info, _ = self._archive(db_session, admin, doc, tmp_path, monkeypatch)
        assert info["name"].startswith(f"reparse_doc{doc.id}_") and info["annotations_kept"] == 1
        with zipfile.ZipFile(info["path"]) as zf:
            assert set(zf.namelist()) == {"report.html", "data.json", "README.txt"}
            data = json.loads(zf.read("data.json"))
            report = zf.read("report.html").decode()
        assert data["format"] == "strada-reparse-archive/1" and data["document"]["id"] == doc.id
        sig_rows = data["tables"]["signals"]["rows"]
        assert sig_rows[0]["id"] == sig.id and sig_rows[0]["description"] == "CRM migration slips to 2027"
        assert data["tables"]["document_passages"]["rows"] and data["tables"]["decision_cases"]["rows"][0]["title"] == "Migrate CRM"
        assert data["annotation_moves"][0]["annotation_id"] == ann.id and data["annotation_moves"][0]["from_type"] == "signal"
        assert data["annotation_moves"][0]["body"] == "Discussed in steering committee"
        for needle in ("CRM migration slips to 2027", "validated by A. Analyst", "Discussed in steering committee", "Annotations kept"):
            assert needle in report

    def test_archive_names_are_validated(self):
        from packages.documents.services import reparse_archive_service as ras
        assert ras.NAME_RE.match("reparse_doc12_20261104_153000.zip")
        assert not ras.NAME_RE.match("../../etc/passwd") and not ras.NAME_RE.match("reparse_doc1_x.zip")


class TestConfirmedReparseRoute:
    def _confirm(self, auth_client, db_session, admin, doc, monkeypatch, tmp_path):
        import os
        import core.inference as inf
        from core.models import get_project_upload_dir, get_setting, set_setting
        def fake_triage(db, doc, filepath, api_key=None, cascade_results=False):
            cs.clear_passages(db, doc.id, cascade=cascade_results)
            db.add(DocumentPassage(document_id=doc.id, content="fresh"))
            return {"passages_created": 1}
        monkeypatch.setattr(inf, "triage_document", fake_triage)
        before = get_setting(db_session, "paths.document_upload_dir", "")
        set_setting(db_session, "paths.document_upload_dir", str(tmp_path), admin.id); db_session.commit()
        project = db_session.query(Project).get(doc.project_id)
        with open(os.path.join(get_project_upload_dir(db_session, project), f"{doc.file_hash[:16]}_{doc.filename}"), "w") as fh:
            fh.write("x")
        return before

    def test_confirmation_archives_keeps_annotations_and_offers_the_download(self, auth_client, db_session, admin, doc, monkeypatch, tmp_path):
        from core.models import WorkAnnotation, set_setting
        sig = _signal(db_session, admin, doc)
        sig_id = sig.id
        ann = _annotation(db_session, admin, doc.project_id, "signal", sig_id, "Keep me")
        ann_id = ann.id
        before = self._confirm(auth_client, db_session, admin, doc, monkeypatch, tmp_path)
        try:
            r = auth_client.post(f"/projects/{doc.project_id}/documents/{doc.id}/reparse", data={"confirm": "1"}, follow_redirects=False)
            assert r.status_code == 303 and "msg=reparsed" in r.headers["location"] and "kept=1" in r.headers["location"]
            name = re.search(r"archive=([^&#]+)", r.headers["location"]).group(1)
            dl = auth_client.get(f"/projects/{doc.project_id}/documents/{doc.id}/reparse-archive/{name}")
            assert dl.status_code == 200 and dl.headers["content-type"] == "application/zip" and dl.content[:2] == b"PK"
            assert auth_client.get(f"/projects/{doc.project_id}/documents/{doc.id}/reparse-archive/..%2Fx.zip").status_code in (404, 422)
            assert auth_client.get(f"/projects/{doc.project_id}/documents/{doc.id + 999}/reparse-archive/{name}").status_code == 404
            lib = auth_client.get(f"/projects/{doc.project_id}/documents").text
            assert name in lib and "Re-parse archives" in lib
            msg = auth_client.get(f"/projects/{doc.project_id}/documents?msg=reparsed&archive={name}&kept=1").text
            assert "download the archive" in msg and "annotation(s) were kept" in msg
        finally:
            set_setting(db_session, "paths.document_upload_dir", before, admin.id); db_session.commit()
        db_session.expire_all()
        assert db_session.query(Signal).filter(Signal.id == sig_id).count() == 0
        assert db_session.query(WorkAnnotation).get(ann_id).object_type == "document"

    def test_no_archive_means_no_deletion(self, auth_client, db_session, admin, doc, monkeypatch, tmp_path):
        from core.models import set_setting
        from packages.documents.services import reparse_archive_service as ras
        sig = _signal(db_session, admin, doc)
        sig_id = sig.id
        before = self._confirm(auth_client, db_session, admin, doc, monkeypatch, tmp_path)
        monkeypatch.setattr(ras, "create_archive", lambda **k: (_ for _ in ()).throw(OSError("disk full")))
        try:
            r = auth_client.post(f"/projects/{doc.project_id}/documents/{doc.id}/reparse", data={"confirm": "1"}, follow_redirects=False)
        finally:
            set_setting(db_session, "paths.document_upload_dir", before, admin.id); db_session.commit()
        assert r.status_code == 303 and r.headers["location"].endswith("reparse-confirm?error=archive")
        db_session.expire_all()
        assert db_session.query(Signal).filter(Signal.id == sig_id).count() == 1
        assert len(_passages(db_session, doc)) == 2

    def test_confirm_page_explains_the_safety_net(self, auth_client, db_session, admin, doc):
        _signal(db_session, admin, doc)
        html = auth_client.get(f"/projects/{doc.project_id}/documents/{doc.id}/reparse-confirm").text
        assert "saved in an archive" in html and "Annotations are never deleted" in html
        assert "safety archive could not be written" in auth_client.get(
            f"/projects/{doc.project_id}/documents/{doc.id}/reparse-confirm?error=archive").text


class TestRestoreFromArchive:
    """Selective re-implantation of archived signals onto the passages of the new parse."""

    def _reparse(self, db, admin, doc, tmp_path, new_texts):
        from core.models import get_setting, set_setting
        from packages.documents.services import reparse_archive_service as ras
        before = get_setting(db, "paths.document_upload_dir", "")
        set_setting(db, "paths.document_upload_dir", str(tmp_path), admin.id); db.commit()
        project = db.query(Project).get(doc.project_id)
        try:
            info = ras.create_archive(db, doc=doc, project=project, user=admin, strada_version="test")
            cs.clear_passages(db, doc.id, cascade=True)
            for t in new_texts:
                db.add(DocumentPassage(document_id=doc.id, content=t))
            db.commit()
            return info
        finally:
            set_setting(db, "paths.document_upload_dir", before, admin.id); db.commit()

    def _restored_here(self, db, doc):
        ids = [p.id for p in _passages(db, doc)]
        return db.query(Signal).filter(Signal.source_passage_id.in_(ids), Signal.description == "CRM migration slips").count()

    def _validated_signal(self, db, admin, doc):
        sig = _signal(db, admin, doc)
        sig.status, sig.intensity, sig.analyst_note, sig.reviewed_by = "validated", "strong", "Confirmed with the CIO", "A. Analyst"
        sig.description = "CRM migration slips"
        db.commit()
        return sig

    def test_signal_comes_back_on_the_matching_new_passage_with_its_work(self, db_session, admin, doc, tmp_path):
        from core.models import WorkAnnotation
        from packages.documents.services import reparse_restore_service as rs
        sig = self._validated_signal(db_session, admin, doc)
        old_id = sig.id
        ann = _annotation(db_session, admin, doc.project_id, "signal", old_id, "Discussed in SteerCo")
        ann_id = ann.id
        info = self._reparse(db_session, admin, doc, tmp_path, ["unrelated text", "One"])        # same text, other case
        payload = rs.load_archive(info["path"])
        plan = rs.plan_restore(db_session, payload, doc.id)["signals"][0]
        assert plan["old_id"] == old_id and plan["passage_id"] and plan["human_work"] and plan["annotations"] == 1
        res = rs.restore_signals(db_session, payload=payload, archive_name=info["name"], doc=doc, user=admin, signal_ids=[old_id])
        db_session.commit()
        new = db_session.query(Signal).get(res["restored"][0]["signal_id"])
        assert new.status == "validated" and new.intensity == "strong" and new.reviewed_by == "A. Analyst"
        assert "Confirmed with the CIO" in new.analyst_note and info["name"] in new.analyst_note
        assert db_session.query(DocumentPassage).get(new.source_passage_id).content == "One"
        assert res["revisions"] == 1 and db_session.query(SignalRevision).filter(SignalRevision.signal_id == new.id).count() == 1
        a = db_session.query(WorkAnnotation).get(ann_id)
        assert (a.object_type, a.object_id) == ("signal", str(new.id)) and not a.stale

    def test_restoring_twice_does_not_duplicate(self, db_session, admin, doc, tmp_path):
        from packages.documents.services import reparse_restore_service as rs
        sig = self._validated_signal(db_session, admin, doc)
        old_id = sig.id
        info = self._reparse(db_session, admin, doc, tmp_path, ["one"])
        payload = rs.load_archive(info["path"])
        kw = dict(payload=payload, archive_name=info["name"], doc=doc, user=admin, signal_ids=[old_id])
        assert len(rs.restore_signals(db_session, **kw)["restored"]) == 1
        db_session.commit()
        again = rs.restore_signals(db_session, **kw)
        assert again["restored"] == [] and again["skipped"][0]["reason"] == "already present"
        assert self._restored_here(db_session, doc) == 1

    def test_no_matching_passage_needs_an_explicit_choice(self, db_session, admin, doc, tmp_path):
        from packages.documents.services import reparse_restore_service as rs
        sig = self._validated_signal(db_session, admin, doc)
        old_id = sig.id
        info = self._reparse(db_session, admin, doc, tmp_path, ["completely different content"])
        payload = rs.load_archive(info["path"])
        kw = dict(payload=payload, archive_name=info["name"], doc=doc, user=admin, signal_ids=[old_id])
        refused = rs.restore_signals(db_session, **kw)
        assert refused["restored"] == [] and "no matching passage" in refused["skipped"][0]["reason"]
        accepted = rs.restore_signals(db_session, allow_unmatched=True, **kw)
        db_session.commit()
        assert db_session.query(Signal).get(accepted["restored"][0]["signal_id"]).source_passage_id is None

    def test_routes_are_restricted_and_work(self, auth_client, db_session, admin, doc, tmp_path):
        from core.models import get_setting, set_setting
        sig = self._validated_signal(db_session, admin, doc)
        old_id = sig.id
        info = self._reparse(db_session, admin, doc, tmp_path, ["one"])
        name = info["name"]
        before = get_setting(db_session, "paths.document_upload_dir", "")
        set_setting(db_session, "paths.document_upload_dir", str(tmp_path), admin.id); db_session.commit()
        base = f"/projects/{doc.project_id}/documents/{doc.id}/reparse-archive/{name}/restore"
        try:
            page = auth_client.get(base)
            assert page.status_code == 200 and "CRM migration slips" in page.text and "Restore selected signals" in page.text
            assert auth_client.get(base.replace(name, "nope.zip")).status_code in (404, 422)
            assert "none" in auth_client.post(base, data={}, follow_redirects=False).headers["location"]
            r = auth_client.post(base, data={"signal_id": [str(old_id)]}, follow_redirects=False)
            assert r.status_code == 303 and "done%3A1%3A0" in r.headers["location"]
        finally:
            set_setting(db_session, "paths.document_upload_dir", before, admin.id); db_session.commit()
        assert self._restored_here(db_session, doc) == 1

    def test_archives_travel_with_project_backups(self, db_session, admin, doc, tmp_path):
        import zipfile, io
        from core.models import get_setting, set_setting
        from packages.core.services import backup_service as bs
        sig = self._validated_signal(db_session, admin, doc)
        info = self._reparse(db_session, admin, doc, tmp_path, ["one"])
        before = get_setting(db_session, "paths.document_upload_dir", "")
        set_setting(db_session, "paths.document_upload_dir", str(tmp_path), admin.id); db_session.commit()
        try:
            data, _ = bs.export_project(db_session, doc.project_id)
        finally:
            set_setting(db_session, "paths.document_upload_dir", before, admin.id); db_session.commit()
        assert f"reparse_archives/{info['name']}" in zipfile.ZipFile(io.BytesIO(data)).namelist()


def test_reparse_impact_emits_no_sqlalchemy_warning(db_session, doc):
    """A .subquery() passed to IN () made SQLAlchemy warn on every re-parse check (seen in the logs)."""
    import warnings

    from sqlalchemy.exc import SAWarning
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        cs.reparse_impact(db_session, doc.id)
    assert not [w for w in caught if issubclass(w.category, SAWarning)]
