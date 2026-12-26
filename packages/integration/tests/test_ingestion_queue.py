"""Background ingestion and e-mails without wasted AI calls (1 Dec 2026)."""
import io
import json
import threading
import zipfile
from email.message import EmailMessage

import pytest

from core.models import DocumentPassage, Project, ProjectDocument, User, set_setting
from packages.documents.services import ingestion_queue as iq
from packages.documents.services import mail_triage_service as mts

X = {"Accept": "application/json"}


@pytest.fixture(scope="module", autouse=True)
def _no_leftover_workers():
    """Pool threads started by an earlier module wait for work up to 35 s and share the queue: they would take
    documents away from the inline run of these tests."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(iq, "IDLE_EXIT_SECONDS", 0)
        for t in [t for t in threading.enumerate() if t.name.startswith("strada-ingest-")]:
            t.join(40)
            assert not t.is_alive(), "an ingestion worker of an earlier test is still running"
    yield


@pytest.fixture(autouse=True)
def _sync(monkeypatch):
    monkeypatch.setenv("STRADA_INGEST_SYNC", "1")         # the pool runs inline: deterministic


def _eml(subject, mid, body, *, sender="Anne Martin <a.martin@example.com>", irt=None, day=3):
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = sender, "Paul Durand <p.durand@example.com>", subject
    m["Date"] = f"Mon, {day:02d} Mar 2025 09:00:00 +0100"
    m["Message-ID"] = mid
    if irt:
        m["In-Reply-To"] = irt
    m.set_content(body)
    return bytes(m)


PARENT = _eml("Data owner for maintenance", "<p1@example.com>",
              "Hello Paul,\n\nWe need a data owner for the maintenance equipment master data before the S/4 migration. "
              "Didier would be the natural choice since his team creates the records during shutdowns.\n\nAnne")
REPLY = _eml("RE: Data owner for maintenance", "<r1@example.com>",
             "Anne,\n\nAgreed. I will ask Didier to take the role from April and to chair the monthly review.\n\nPaul\n\n"
             "-----Original Message-----\nFrom: Anne Martin\nSent: Monday 3 March 2025 09:00\n\n"
             "Hello Paul,\n\nWe need a data owner for the maintenance equipment master data before the S/4 migration. "
             "Didier would be the natural choice since his team creates the records during shutdowns.\n\nAnne",
             sender="Paul Durand <p.durand@example.com>", irt="<p1@example.com>", day=4)


def _project(db, name):
    p = Project(name=name)
    db.add(p)
    db.commit()
    return p


def _upload(client, pid, name, data, background=True):
    return client.post(f"/projects/{pid}/documents/upload", headers=X,
                       files={"files": (name, data, "message/rfc822")}, data={"background": "1" if background else ""})


def _doc(db, pid, name):
    db.expire_all()
    return db.query(ProjectDocument).filter(ProjectDocument.project_id == pid, ProjectDocument.filename == name).one()


def _passages(db, doc):
    return db.query(DocumentPassage).filter(DocumentPassage.document_id == doc.id).order_by(DocumentPassage.id).all()


def test_an_email_is_classified_from_its_headers_and_queued_then_triaged(auth_client, db_session):
    p = _project(db_session, "Ingest mail")
    r = _upload(auth_client, p.id, "parent.eml", PARENT)
    assert r.json()["results"][0]["status"] == "queued"
    doc = _doc(db_session, p.id, "parent.eml")
    assert doc.ingest_state == iq.DONE and doc.status == "parsed"
    assert doc.title == "Data owner for maintenance" and doc.document_date == "2025-03"
    assert doc.email_message_id == "<p1@example.com>"
    assert all(not ps.metadata_skipped for ps in _passages(db_session, doc))


def test_quoted_history_is_set_aside_when_the_original_is_in_the_corpus_in_either_order(auth_client, db_session):
    p = _project(db_session, "Ingest thread")
    _upload(auth_client, p.id, "reply.eml", REPLY)                  # the reply arrives first
    reply = _doc(db_session, p.id, "reply.eml")
    quoted = [ps for ps in _passages(db_session, reply) if ps.email_chain_position]
    assert quoted and not any(ps.metadata_skipped for ps in quoted)  # original not there yet: kept
    _upload(auth_client, p.id, "parent.eml", PARENT)                 # the original arrives
    db_session.expire_all()
    quoted = [ps for ps in _passages(db_session, reply) if ps.email_chain_position]
    assert all(ps.metadata_skipped for ps in quoted)
    assert json.loads(quoted[0].chunk_metadata)["skipped_reason"] == mts.SKIP_QUOTED
    own = [ps for ps in _passages(db_session, reply) if not ps.email_chain_position]
    assert own and not any(ps.metadata_skipped for ps in own)       # the new text is analysed


def test_automatic_emails_are_kept_but_set_aside(auth_client, db_session):
    p = _project(db_session, "Ingest auto")
    user = db_session.query(User).first()
    set_setting(db_session, "ingestion.mail_ignore_senders", "canteen@, newsletter@", user_id=user.id)
    db_session.commit()
    auto = _eml("Automatic reply: Data owner", "<a1@example.com>", "I am out of the office until Monday 10 March with limited access to my mailbox. "
                "For urgent matters please contact the maintenance planning office.")
    menu = _eml("Menus of the week", "<m1@example.com>", "Menus of the week. Monday: fish of the day with vegetables. Tuesday: pasta. Wednesday: "
                "chicken curry. Thursday: vegetable lasagna. Friday: mussels and fries.", sender="Canteen <canteen@example.com>")
    _upload(auth_client, p.id, "auto.eml", auto)
    _upload(auth_client, p.id, "menu.eml", menu)
    for name in ("auto.eml", "menu.eml"):
        ps = _passages(db_session, _doc(db_session, p.id, name))
        assert ps and all(x.metadata_skipped for x in ps), name
        assert json.loads(ps[0].chunk_metadata)["skipped_reason"] == mts.SKIP_AUTOMATIC


def test_a_zip_archive_is_flattened_stored_and_queued(auth_client, db_session):
    p = _project(db_session, "Ingest zip")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("2025/2025-03/parent.eml", PARENT)
        zf.writestr("2025/2025-03/reply.eml", REPLY)
        zf.writestr("2025/notes.txt", "Steering committee notes: the data owner role is confirmed for April 2025.")
        zf.writestr("2025/tool.exe", b"MZ")
        zf.writestr("__MACOSX/._parent.eml", b"x")
        zf.writestr("copy/parent.eml", PARENT)                       # duplicate content
    r = auth_client.post(f"/projects/{p.id}/documents/import-zip", headers=X,
                         files={"archive": ("mailbox.zip", buf.getvalue(), "application/zip")})
    s = r.json()
    assert (s["stored"], s["duplicates"], s["refused"], s["skipped"]) == (3, 1, 1, 1)
    prog = auth_client.get(f"/projects/{p.id}/documents/ingestion-status", headers=X).json()
    assert prog["total"] == 3 and prog["done"] == 3 and not prog["active"]
    reply = _doc(db_session, p.id, "reply.eml")                       # parent triaged first (by date): quotes set aside
    assert all(ps.metadata_skipped for ps in _passages(db_session, reply) if ps.email_chain_position)


def test_a_reader_cannot_import_an_archive(client, db_session):
    p = _project(db_session, "Ingest reader")
    r = client.post(f"/projects/{p.id}/documents/import-zip", headers=X,
                    files={"archive": ("a.zip", b"PK", "application/zip")}, follow_redirects=False)
    assert r.status_code in (303, 401, 403)


def test_what_was_queued_at_shutdown_is_triaged_at_startup(auth_client, db_session):
    p = _project(db_session, "Ingest resume")
    _upload(auth_client, p.id, "parent.eml", PARENT, background=True)
    doc = _doc(db_session, p.id, "parent.eml")
    doc.ingest_state = iq.RUNNING                                     # the server stopped mid-triage
    db_session.commit()
    assert iq.resume_at_startup() >= 1
    assert _doc(db_session, p.id, "parent.eml").ingest_state == iq.DONE


def test_pool_size_follows_the_backend_and_the_machine(monkeypatch):
    monkeypatch.setattr(iq.os, "cpu_count", lambda: 12)
    monkeypatch.setenv("STRADA_INGEST_WORKERS", "3")
    assert iq.pool_size() == 3
    monkeypatch.setenv("STRADA_INGEST_WORKERS", "40")
    assert iq.pool_size() == 10                                       # cores minus two
    monkeypatch.delenv("STRADA_INGEST_WORKERS")
    monkeypatch.setattr("core.pipeline._anthropic._get_backend_config", lambda db=None: {"backend": "ollama"})
    assert iq.pool_size() == 2
    monkeypatch.setattr("core.pipeline._anthropic._get_backend_config", lambda db=None: {"backend": "anthropic"})
    assert iq.pool_size() == 6


def test_passage_metadata_is_classified_ten_per_call_across_documents(auth_client, db_session, monkeypatch):
    calls = []

    def fake(passages, *, doc_type="", api_key, batch_size=10):
        calls.append(len(passages))
        return [{"passage_id": p.id, "dom_dimension": "data", "maturity_relevance": 2, "metadata_confidence": 0.8}
                for p in passages]
    monkeypatch.setattr("core.pipeline.signal_service.classify_chunk_metadata", fake)
    monkeypatch.setattr("core.ai_json.get_api_key", lambda db: "test-key")
    p = _project(db_session, "Ingest batches")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for i in range(12):
            zf.writestr(f"m{i}.eml", _eml(f"Weekly maintenance backlog {i}", f"<b{i}@example.com>",
                                          f"Backlog of week {i}: {20 + i} open work orders, three waiting for spare parts from "
                                          "the warehouse, the instrumentation delay is shrinking.", day=1 + i))
    auth_client.post(f"/projects/{p.id}/documents/import-zip", headers=X,
                     files={"archive": ("week.zip", buf.getvalue(), "application/zip")})
    assert sum(calls) == 12 and len(calls) == 2 and max(calls) == 10          # 2 calls instead of 12
    db_session.expire_all()
    docs = db_session.query(ProjectDocument).filter(ProjectDocument.project_id == p.id).all()
    assert len(docs) == 12 and all(d.metadata_ready for d in docs)
    assert all('"maturity_relevance"' in (ps.chunk_metadata or "") for d in docs for ps in _passages(db_session, d))


def test_an_upload_interrupted_by_a_stop_is_triaged_at_startup(auth_client, db_session):
    p = _project(db_session, "Ingest stranded")
    _upload(auth_client, p.id, "parent.eml", PARENT, background=False)
    doc = _doc(db_session, p.id, "parent.eml")
    doc.status, doc.ingest_state = "parsing", None            # the old version was stopped mid-triage
    db_session.commit()
    assert iq.resume_at_startup() >= 1
    d = _doc(db_session, p.id, "parent.eml")
    assert d.status == "parsed" and d.ingest_state == iq.DONE
