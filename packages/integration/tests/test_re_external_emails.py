"""F-02: Realization actors without a STRADA account are e-mailed (they were only logged)."""
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.models import Base, Project, set_setting
from packages.notifications.services import email_digest_service as digest
from packages.notifications.services import re_stakeholder_service as svc

EXT = [
    {"email": "Eric@x.org", "role": "project_manager", "re_name": "MDM hub", "message": "<b>plan</b> may change"},
    {"email": "eric@x.org", "role": "architect", "re_name": "Data lake", "message": "review the design"},
    {"email": "not-an-address", "role": "sponsor", "re_name": "MDM hub", "message": "x"},
    {"email": "sue@y.com", "role": "sponsor", "re_name": "MDM hub", "message": ""},
]


@pytest.fixture()
def db(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine)()
    s.add(Project(id=1, name="Group data office"))
    s.commit()
    sent = []
    monkeypatch.setattr(digest, "_send_smtp", lambda cfg, to, subject, html, plain: sent.append((to, subject, html, plain)) or True)
    s.sent = sent
    return s


def _smtp(db):
    set_setting(db, "smtp_host", "mail.example.org")
    set_setting(db, "smtp_from", "data.office@example.org")
    db.commit()


def test_one_mail_per_person_grouping_roles_and_realizations(db):
    _smtp(db)
    out = svc.send_external_emails(db, project_id=1, external_emails=EXT, event_type="decision_case", background=False)
    assert out == {"queued": 1} and len(db.sent) == 1          # invalid address and empty message dropped
    to, subject, html, plain = db.sent[0]
    assert to == "Eric@x.org" and "Group data office" in subject and "decision" in subject
    assert "review the design" in plain and "project manager and architect" in plain
    assert "MDM hub, Data lake" in plain and "do not need a STRADA account" in plain
    assert "&lt;b&gt;plan&lt;/b&gt;" in html and "<b>plan</b>" not in html


def test_nothing_is_sent_without_smtp_or_when_switched_off(db):
    assert svc.send_external_emails(db, project_id=1, external_emails=EXT, event_type="decision_case",
                                    background=False)["skipped"] == "smtp_not_configured"
    _smtp(db)
    set_setting(db, "re_external_emails", "false")
    db.commit()
    assert svc.send_external_emails(db, project_id=1, external_emails=EXT, event_type="decision_case",
                                    background=False)["skipped"] == "disabled"
    assert db.sent == []


def test_the_notification_path_triggers_the_send(db, monkeypatch):
    _smtp(db)
    calls = []
    monkeypatch.setattr(svc, "send_external_emails", lambda d, **kw: calls.append(kw))
    svc._send_notifications(db, project_id=1, audience={}, external_emails=EXT[:1], event_type="roadmap_change")
    assert calls and calls[0]["event_type"] == "roadmap_change" and calls[0]["external_emails"] == EXT[:1]
