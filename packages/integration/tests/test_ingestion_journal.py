"""Arrival journal (V75-1 step 1, SPEC-arrival-journal-and-replay §4): one `received` event per arrival, whatever
the channel; events outlive their document; the journal has no update or delete path; a failure to write an
event never stops an ingestion; m120 back-fills the existing documents once.
"""
import io
import os
import pathlib
import zipfile
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from core.models import Base

pytestmark = pytest.mark.skipif(bool(os.environ.get("STRADA_TEST_DB_URL")),
                                reason="SQLite-specific (private in-memory engine)")

ROOT = pathlib.Path(__file__).resolve().parents[3]


@pytest.fixture()
def engine():
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)

    @event.listens_for(eng, "connect")
    def _fk(conn, _):
        conn.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(eng)
    return eng


@pytest.fixture()
def db(engine):
    s = sessionmaker(bind=engine)()
    yield s
    s.close()


def _world(db):
    from core.models import Project, User
    u = User(username="a", display_name="A", password_hash="x", role="analyst"); db.add(u); db.flush()
    p = Project(name="P", tenant_id="default"); db.add(p); db.commit()
    return u, p


def _events(db, **flt):
    from core.models import IngestionEvent
    q = db.query(IngestionEvent)
    for k, v in flt.items():
        q = q.filter(getattr(IngestionEvent, k) == v)
    return q.order_by(IngestionEvent.id).all()


# ── Upload and zip ───────────────────────────────────────────────────────────────────────────────────────────

def test_an_upload_writes_one_received_event_and_a_duplicate_none(db, tmp_path):
    from api.routes.documents_crud import _store_file
    u, p = _world(db)
    doc, _ = _store_file(db, p, u, str(tmp_path), "plan.txt", b"Data strategy 2026", batch_key="b1")
    dup, res = _store_file(db, p, u, str(tmp_path), "plan-copy.txt", b"Data strategy 2026")
    ev = _events(db, event="received")
    assert dup is None and res["status"] == "duplicate"
    assert len(ev) == 1
    e = ev[0]
    assert (e.document_id, e.channel, e.batch_key, e.actor_id) == (doc.id, "upload", "b1", u.id)
    assert e.content_hash == doc.file_hash and e.occurred_at is not None


def test_a_zip_import_journals_each_member_with_its_path(db, tmp_path):
    from api.routes import documents_crud
    u, p = _world(db)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("mails/2022/a.txt", "first")
        zf.writestr("mails/2022/b.txt", "second")
    with patch("packages.documents.services.ingestion_queue.enqueue"):
        summary = documents_crud._import_zip_sync(db, p, u, str(tmp_path), buf, "", None)
    ev = _events(db, event="received")
    assert summary["stored"] == 2 and len(ev) == 2
    assert {e.channel for e in ev} == {"zip"}
    assert {e.source_ref for e in ev} == {"mails/2022/a.txt", "mails/2022/b.txt"}
    assert len({e.batch_key for e in ev}) == 1          # one archive, one batch


# ── E-mail and tickets ───────────────────────────────────────────────────────────────────────────────────────

RAW = (b"From: boss@corp.com\r\nTo: strada@corp.com\r\nSubject: Report\r\nMessage-ID: <m1@corp.com>\r\n"
       b"Date: Mon, 10 Mar 2025 09:00:00 +0000\r\nContent-Type: text/plain; charset=utf-8\r\n\r\nBody.")


def test_an_email_is_journalled_with_its_channel_message_id_and_sending_date(db, engine):
    from core.models import ProjectDocument
    from packages.email_ingestion.models import EmailIngestionLog
    from packages.email_ingestion.services.ingestion_service import process_raw_email
    EmailIngestionLog.__table__.create(engine, checkfirst=True)      # e-mail models live on their own metadata
    u, p = _world(db)
    doc = ProjectDocument(project_id=p.id, uploaded_by=u.id, filename="Report.txt", file_hash="h" * 64)
    db.add(doc); db.flush()
    sys_cfg = SimpleNamespace(connector_type="imap", max_attachment_mb=25, allowed_filetypes_list=["pdf"])
    proj_cfg = SimpleNamespace(project_id=p.id, routing_mode="all", subject_prefix="", blocked_senders_list=[],
                               allowed_senders_list=[], allowed_filetypes_list=[], store_email_body=True,
                               store_thread=False, store_attachments=False)
    with patch("packages.documents.services.document_service.create_document", return_value=(doc, "/x", False)):
        process_raw_email(db, sys_cfg, proj_cfg, RAW, batch_key="fetch-1")
    db.commit()
    (e,) = _events(db, event="received")
    assert (e.channel, e.source_ref, e.written_at, e.batch_key) == ("email_imap", "<m1@corp.com>",
                                                                    "2025-03-10 09:00", "fetch-1")


def test_a_ticket_becomes_a_queued_document_of_the_flux(db, engine, tmp_path):
    """V75-9: the ticket is also a small text document queued for triage, so the flux run reads it."""
    from migrations import m078_ticket_ingestion
    from packages.ticket_ingestion.services.ticket_service import ingest_ticket
    m078_ticket_ingestion.run(engine)
    _, p = _world(db)
    with patch("packages.documents.services.ingestion_queue.start") as start:
        ingest_ticket(db, project_id=p.id, ticket_id="DQ-42", ticket_system="jira", title="Duplicate customers",
                      description="The CRM holds 3,000 duplicate customer records.", ticket_type="data_quality")
        ingest_ticket(db, project_id=p.id, ticket_id="DQ-42", ticket_system="jira", title="Duplicate customers")
    db.commit()
    ev = _events(db, event="received")
    assert len(ev) == 1                                  # the second delivery is a known ticket: no arrival
    from core.models import ProjectDocument
    doc = db.get(ProjectDocument, ev[0].document_id)
    assert ev[0].channel == "ticket_jira" and doc.ingest_state == "queued" and "DQ-42" in doc.title
    start.assert_called_once()


# ── Life of a document ───────────────────────────────────────────────────────────────────────────────────────

def test_the_events_outlive_a_deleted_document(db, tmp_path):
    from api.routes.documents_crud import _store_file
    from packages.documents.services.document_deletion_service import delete_document as _delete_document_cascade
    u, p = _world(db)
    doc, _ = _store_file(db, p, u, str(tmp_path), "old.txt", b"old")
    doc_id = doc.id
    _delete_document_cascade(db, doc_id, p.id)
    db.commit()
    ev = _events(db)
    assert [e.event for e in ev] == ["received", "deleted"]
    assert all(e.document_id is None for e in ev)        # the document is gone, its history is not
    assert '"document_id": %d' % doc_id in ev[1].detail


def test_a_version_link_journals_the_superseded_document(db):
    from core.models import ProjectDocument
    from packages.documents.services import document_version_service as dvs
    u, p = _world(db)
    old = ProjectDocument(project_id=p.id, uploaded_by=u.id, filename="v1.pdf")
    new = ProjectDocument(project_id=p.id, uploaded_by=u.id, filename="v2.pdf")
    db.add_all([old, new]); db.flush()
    with patch.object(dvs, "preview", return_value={"ok": True, "as_of": "2024", "signals_superseded": 0}):
        dvs.link(db, new, old, user=u)
    db.commit()
    (e,) = _events(db, event="superseded")
    assert e.document_id == old.id and '"by_document_id": %d' % new.id in e.detail


# ── The helper ──────────────────────────────────────────────────────────────────────────────────────────────

def test_a_failed_write_never_stops_the_caller(db):
    from core import journal
    from core.models import Project
    _, p = _world(db)
    assert journal.record(db, 999999, "received", channel="upload") is False   # no such project: FK refused
    assert journal.record(db, p.id, "exploded") is False                       # unknown event
    db.add(Project(name="Q", tenant_id="default")); db.commit()                  # the session still works
    assert _events(db) == []


def test_an_unknown_channel_is_recorded_as_unknown(db):
    from core import journal
    _, p = _world(db)
    assert journal.record(db, p.id, "received", channel="carrier pigeon")
    db.commit()
    assert _events(db)[0].channel == "unknown"


def test_mail_dates_are_normalised():
    from core.journal import mail_written_at
    assert mail_written_at("Mon, 24 Oct 2022 10:05:00 +0200") == "2022-10-24 10:05"
    assert mail_written_at("not a date") is None and mail_written_at("") is None


def test_the_journal_has_no_update_or_delete_path():
    """Only core/journal.py creates events; no code updates or deletes them (the FK SET NULL aside)."""
    offenders = []
    for path in list(ROOT.glob("api/**/*.py")) + list(ROOT.glob("packages/**/*.py")) + list(ROOT.glob("core/**/*.py")):
        if "tests" in path.parts or path.name in ("journal.py", "documents.py"):
            continue
        src = path.read_text(encoding="utf-8", errors="replace")
        if "IngestionEvent(" in src or "UPDATE ingestion_events" in src or "DELETE FROM ingestion_events" in src:
            offenders.append(str(path.relative_to(ROOT)))
    assert offenders == []
    import core.journal as j
    public = {n for n in dir(j) if not n.startswith("_") and callable(getattr(j, n))}
    assert not {n for n in public if "delete" in n or "update" in n}


# ── Migration ───────────────────────────────────────────────────────────────────────────────────────────────

def test_m120_backfills_each_document_once(engine, db):
    from core.models import IngestionEvent, ProjectDocument
    from migrations import m120_ingestion_events as m120
    u, p = _world(db)
    db.add_all([ProjectDocument(project_id=p.id, uploaded_by=u.id, filename="a.pdf", document_date="2021"),
                ProjectDocument(project_id=p.id, uploaded_by=u.id, filename="b.eml", email_message_id="<x@y>")])
    db.commit()
    IngestionEvent.__table__.drop(engine)
    m120.run(engine)
    m120.run(engine)                                     # idempotent
    with engine.connect() as c:
        rows = c.execute(text("SELECT channel, source_ref, written_at, detail FROM ingestion_events "
                              "ORDER BY document_id")).fetchall()
    assert [r[0] for r in rows] == ["unknown", "email_unknown"]
    assert rows[0][2] == "2021" and rows[1][1] == "<x@y>"
    assert all('"backfilled": true' in r[3] for r in rows)
