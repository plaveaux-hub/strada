"""A document replacing an earlier version (decided 17 November 2026).

Linking supersedes the earlier version's current signals as of the newer version's date; their
history stands; unlinking restores them; a late-validated signal of the old version is superseded.
"""
import pytest

from core.models import (
    AnalysisRun, DocumentPassage, DOMNode, Project, ProjectDocument, Signal, SignalRevision,
    SignalTension, User,
)
from packages.documents.services import document_version_service as dv

X = {"X-Requested-With": "XMLHttpRequest"}


def test_issues_of_a_series_are_not_versions():
    class D:
        def __init__(self, title, cs=None, ce=None):
            self.title, self.filename, self.coverage_start, self.coverage_end = title, title, cs, ce
    assert dv.is_series(D("Steering minutes March"), D("Steering minutes June"))
    assert dv.is_series(D("Annual Report 2023"), D("Annual Report 2024"))
    assert dv.is_series(D("Quality assessment", "2024-Q2", "2024-Q2"), D("Quality assessment", "2024-Q3", "2024-Q3"))
    assert not dv.is_series(D("Data Governance Charter", "2023", "2025"), D("Data Governance Charter v2", "2025", "2027"))
    assert not dv.is_series(D("Data Strategy v1"), D("Data Strategy v2 final"))


def test_title_key_ignores_versions_dates_and_draft_words():
    k = dv.title_key
    assert k("Data Strategy v1.2 - DRAFT.docx") == k("Data Strategy v2 final") == "data strategy"
    assert k("Annual Report 2023") == k("Annual Report 2024") == "annual report"
    assert k("Steering minutes 2025-03-18") == k("Steering minutes 2025-06") == "steering minutes"
    assert k("MDM rev 3 (Q2 2024)") == "mdm"


@pytest.fixture
def world(auth_client, db_session):   # auth_client: the app start loads the DOM taxonomy
    user = db_session.query(User).first()
    p = Project(name="Versions")
    db_session.add(p)
    db_session.commit()
    dc = db_session.query(DOMNode).filter(DOMNode.level == "l2_capability").order_by(DOMNode.id).first().id

    def doc(title, written):
        d = ProjectDocument(project_id=p.id, uploaded_by=user.id, filename=title + ".docx", title=title,
                            file_type="docx", file_size=1000, status="parsed", passage_count=1,
                            document_date=written)
        db_session.add(d)
        db_session.commit()
        passage = DocumentPassage(document_id=d.id, content="...", page_number=1)
        db_session.add(passage)
        db_session.commit()
        return d, passage

    run = AnalysisRun(project_id=p.id, launched_by=user.id, run_number=1)
    db_session.add(run)
    db_session.commit()

    def sig(passage, **kw):
        kw.setdefault("status", "validated")
        s = Signal(project_id=p.id, analysis_run_id=run.id, source_passage_id=passage.id, dc_anchor_id=dc,
                   description="x", ppsd_dimension="data", valid_from="2023", valid_to="2023", **kw)
        db_session.add(s)
        db_session.commit()
        return s

    v1, p1 = doc("Data Strategy v1", "2023-02")
    v2, p2 = doc("Data Strategy v2 final", "2024-06")
    other, _ = doc("Cloud business case", "2023-09")
    return p, v1, p1, v2, p2, other, sig, dc


def test_candidates_are_earlier_documents_with_the_same_title(db_session, world):
    p, v1, p1, v2, p2, other, sig, dc = world
    assert [c["id"] for c in dv.candidates(db_session, v2)] == [v1.id]
    assert dv.candidates(db_session, v1) == []                     # v2 is later, not earlier


def test_linking_supersedes_current_signals_as_of_the_new_version_and_unlinking_restores(auth_client, db_session, world):
    p, v1, p1, v2, p2, other, sig, dc = world
    a = sig(p1, direction="degradation")
    b = sig(p1, status="proposed")
    c = sig(p2, direction="reinforcement")
    t = SignalTension(project_id=p.id, signal_a_id=a.id, signal_b_id=c.id, dc_anchor_id=dc, status="active")
    db_session.add(t)
    db_session.commit()

    prev = auth_client.get(f"/projects/{p.id}/documents/{v2.id}/version-preview?older_id={v1.id}", headers=X).json()
    assert prev["ok"] and prev["signals_superseded"] == 1 and prev["as_of"] == "2024-06"
    bad = auth_client.get(f"/projects/{p.id}/documents/{v2.id}/version-preview?older_id={v2.id}", headers=X).json()
    assert not bad["ok"]

    r = auth_client.post(f"/projects/{p.id}/documents/{v2.id}/version-link", data={"older_id": str(v1.id)},
                         headers={**X, "Accept": "application/json"})
    assert r.json()["ok"] is True
    db_session.expire_all()
    a = db_session.get(Signal, a.id)
    assert (a.temporal_status, a.superseded_on, a.superseded_by_document_id) == ("superseded", "2024-06", v2.id)
    assert (a.valid_from, a.valid_to) == ("2023", "2023")          # its history stands
    assert db_session.get(SignalTension, t.id).status == "superseded"
    assert db_session.query(SignalRevision).filter_by(signal_id=a.id, revision_type="late_arrival_fact").count() == 1
    assert db_session.get(ProjectDocument, v2.id).supersedes_document_id == v1.id

    # the old version cannot be replaced twice, and cycles are refused
    r = auth_client.post(f"/projects/{p.id}/documents/{other.id}/version-link", data={"older_id": str(v1.id)},
                         headers={**X, "Accept": "application/json"})
    assert r.status_code == 400 and "already replaced" in r.json()["error"]
    r = auth_client.post(f"/projects/{p.id}/documents/{v1.id}/version-link", data={"older_id": str(v2.id)},
                         headers={**X, "Accept": "application/json"})
    assert r.status_code == 400

    # a signal of the old version validated later is superseded at once
    r = auth_client.post(f"/projects/{p.id}/documents/signals/{b.id}/validate", headers=X)
    db_session.expire_all()
    b = db_session.get(Signal, b.id)
    assert (b.status, b.temporal_status, b.superseded_on) == ("validated", "superseded", "2024-06")

    page = auth_client.get(f"/projects/{p.id}/documents")
    assert "replaced by" in page.text and "↺ replaces" in page.text

    auth_client.post(f"/projects/{p.id}/documents/{v2.id}/version-link", data={"older_id": "0"}, headers=X)
    db_session.expire_all()
    assert {s.temporal_status for s in db_session.query(Signal).filter(Signal.id.in_([a.id, b.id]))} == {"active"}
    assert db_session.get(Signal, a.id).superseded_on is None
    assert db_session.get(ProjectDocument, v2.id).supersedes_document_id is None


def test_the_library_proposes_the_link(auth_client, db_session, world):
    p, v1, p1, v2, p2, other, sig, dc = world
    page = auth_client.get(f"/projects/{p.id}/documents")
    assert page.status_code == 200
    assert "New version of “Data Strategy v1”?" in page.text and f'data-older-id="{v1.id}"' in page.text


def test_m100_is_idempotent(tmp_path):
    from sqlalchemy import create_engine, text
    from migrations import m100_document_versions as m
    eng = create_engine(f"sqlite:///{tmp_path / 'm100.db'}")
    with eng.begin() as c:
        c.execute(text("CREATE TABLE project_documents (id INTEGER PRIMARY KEY)"))
        c.execute(text("CREATE TABLE signals (id INTEGER PRIMARY KEY)"))
    assert len(m.run(eng)["done"]) == 3
    assert m.run(eng)["done"] == []
