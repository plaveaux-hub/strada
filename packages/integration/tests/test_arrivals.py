"""Arrival timeline and latencies (V75-1 step 4): received documents per ISO week and channel, back-filled arrivals
kept off the curve, signals created / validated per week, written → received and created → reviewed latencies."""
from datetime import date, datetime

from core import journal
from core.models import IngestionEvent, Project, Signal, User
from packages.documents.services import arrival_service as arr


def _project(db):
    p = Project(name="Arrivals")
    db.add(p)
    db.commit()
    return p


def _received(db, pid, when, channel, written=None, backfilled=False):
    journal.record(db, pid, "received", channel=channel, written_at=written,
                   detail={"backfilled": True} if backfilled else None)
    db.flush()
    ev = db.query(IngestionEvent).order_by(IngestionEvent.id.desc()).first()
    ev.occurred_at = when


def test_weeks_and_channels(client, db_session):
    p = _project(db_session)
    _received(db_session, p.id, datetime(2026, 12, 1, 10), "email_imap", "2026-11-28 09:00")
    _received(db_session, p.id, datetime(2026, 12, 2, 10), "upload")
    _received(db_session, p.id, datetime(2026, 12, 16, 10), "email_imap", "2026-12-15 08:00")
    _received(db_session, p.id, datetime(2025, 1, 1), "unknown", backfilled=True)
    db_session.commit()
    tl = arr.timeline(db_session, p.id)
    assert tl["weeks"] == ["2026-W49", "2026-W50", "2026-W51"]                  # the empty week is kept
    assert tl["channels"] == {"email_imap": [1, 0, 1], "upload": [1, 0, 0]} and tl["backfilled"] == 1
    lat = arr.latencies(db_session, p.id)["written_to_received"]
    assert lat["email_imap"] == {"n": 2, "median": 2.0, "p90": 3}               # 3 days and 1 day
    assert "upload" not in lat                                                  # no written day


def test_signals_created_and_reviewed(client, db_session):
    from packages.integration.tests.test_temporality import _signal, _world
    p, passage, run, _ = _world(db_session, "Arrivals signals", coverage_start="2025")
    s = _signal(db_session, p, passage, run)
    s.created_at, s.reviewed_at, s.status = datetime(2026, 12, 7, 9), datetime(2026, 12, 9, 9), "validated"
    db_session.commit()
    tl = arr.timeline(db_session, p.id)
    assert tl["weeks"] == ["2026-W50"] and tl["created"] == [1] and tl["validated"] == [1]
    assert arr.latencies(db_session, p.id)["created_to_validated"] == {"n": 1, "median": 2.0, "p90": 2.0}
    assert arr.timeline(db_session, p.id, since=date(2027, 1, 1))["weeks"] == []


def test_page(auth_client, db_session):
    p = _project(db_session)
    _received(db_session, p.id, datetime(2026, 12, 1, 10), "zip")
    db_session.commit()
    r = auth_client.get(f"/projects/{p.id}/documents/arrivals")
    assert r.status_code == 200 and "arrivals-chart" in r.text and "2026-W49" in r.text
    assert auth_client.get(f"/projects/{p.id}/documents/arrivals?since=nonsense").status_code == 200
