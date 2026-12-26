"""V75-9 — continuous intake: a nightly run reads the documents that arrived since the last run that read them."""
import json
from datetime import date, datetime

from core.models import AnalysisRun, ProjectDocument
from packages.documents.services import flux_service as fx
from packages.integration.tests.test_temporality import _world


def _doc(db, p, user_id, name, **kw):
    kw.setdefault("status", "parsed")
    kw.setdefault("passage_count", 3)
    d = ProjectDocument(project_id=p.id, uploaded_by=user_id, filename=name, title=name, file_hash=name, **kw)
    db.add(d)
    db.commit()
    return d


def _arrived(db, p, doc, channel="email_imap"):
    from core import journal
    journal.record(db, p.id, "received", document_id=doc.id, channel=channel)
    db.commit()


def test_the_flux_reads_arrivals_not_the_backlog(db_session):
    """15 Dec 2026: the first flux run took the 2,368 documents of the UAT corpus that no run had read."""
    p, passage, run, admin = _world(db_session, "Flux pending")
    _doc(db_session, p, admin.id, "backlog.pdf")                    # uploaded by hand, before the flux: batch work
    read = _doc(db_session, p, admin.id, "read.eml")
    _arrived(db_session, p, read)
    run.document_ids = json.dumps([read.id])
    mail = _doc(db_session, p, admin.id, "new.eml")
    _arrived(db_session, p, mail)
    _arrived(db_session, p, _doc(db_session, p, admin.id, "empty.eml", passage_count=0))
    _arrived(db_session, p, _doc(db_session, p, admin.id, "dropped.eml"), "email_unknown")   # back-filled file
    db_session.commit()
    assert [d.id for d in fx.pending_documents(db_session, p.id)] == [mail.id]
    fx.set_enabled(db_session, p.id, True)                            # from now on, hand uploads join the flux
    db_session.commit()
    later = _doc(db_session, p, admin.id, "later.pdf")
    assert [d.id for d in fx.pending_documents(db_session, p.id)] == [mail.id, later.id]


def test_the_flux_run_is_an_ordinary_run_over_the_pending_documents(db_session):
    p, passage, run, admin = _world(db_session, "Flux run")
    run.document_ids = json.dumps([])
    new = _doc(db_session, p, admin.id, "mail.eml")
    _arrived(db_session, p, new)
    run_id = fx.create_flux_run(db_session, p.id, date(2026, 12, 16))
    r = db_session.get(AnalysisRun, run_id)
    assert r.label == "Flux — 2026-12-16" and json.loads(r.document_ids) == [new.id]
    assert fx.pending_documents(db_session, p.id) == []
    assert fx.create_flux_run(db_session, p.id) is None             # nothing arrived since
    assert fx.state(db_session, p.id)["last"]["id"] == run_id


def test_the_nightly_run_is_opt_in_and_runs_once_a_day(db_session, monkeypatch):
    p, *_ = _world(db_session, "Flux opt-in")
    assert not fx.is_enabled(db_session, p.id)
    fx.set_enabled(db_session, p.id, True)
    db_session.commit()
    assert fx.is_enabled(db_session, p.id)
    seen = []
    monkeypatch.setattr(fx, "run_all", lambda db, day: seen.append(day))
    monkeypatch.setattr(fx, "_last_day", None)
    monkeypatch.setattr("core.database.SessionLocal", lambda: db_session.__class__(bind=db_session.get_bind()))
    assert not fx._tick(datetime(2026, 12, 16, fx.RUN_HOUR - 1, 59)) if fx.RUN_HOUR else True
    assert fx._tick(datetime(2026, 12, 16, fx.RUN_HOUR, 5))
    assert not fx._tick(datetime(2026, 12, 16, fx.RUN_HOUR + 1, 0))   # once a day
    assert seen == [date(2026, 12, 16)]


def test_the_settings_card_enables_the_run(auth_client, db_session):
    p, *_ = _world(db_session, "Flux card")
    page = auth_client.get(f"/projects/{p.id}/settings?tab=email").text
    assert "Continuous intake" in page and "Enable the nightly run" in page
    r = auth_client.post(f"/projects/{p.id}/documents/flux/settings", data={"enabled": "1"}, follow_redirects=False)
    assert r.status_code == 303
    db_session.expire_all()
    assert fx.is_enabled(db_session, p.id)
    r = auth_client.post(f"/projects/{p.id}/documents/flux/run", follow_redirects=False)
    assert r.status_code == 303 and "flux=none" in r.headers["location"]


def test_the_inbox_routes_signals_by_dc_attribution(db_session):
    from core.models import DOMActivation, DOMNode, Signal
    from packages.documents.services import analyst_service as asv
    p, passage, run, admin = _world(db_session, "Flux routing")
    for i in ("FX.L3.A", "FX.L3.B"):
        if db_session.get(DOMNode, i) is None:
            db_session.add(DOMNode(id=i, level="l3_sub_capability", label_en=i, label_fr=i))
    db_session.commit()
    db_session.add_all([DOMActivation(project_id=p.id, dom_node_id="FX.L3.A", active=True, assigned_to=admin.id),
                        DOMActivation(project_id=p.id, dom_node_id="FX.L3.B", active=True)])
    a = Signal(project_id=p.id, analysis_run_id=run.id, source_passage_id=passage.id, description="mine",
               dc_anchor_id="FX.L3.A", ppsd_dimension="data", status="proposed")
    b = Signal(project_id=p.id, analysis_run_id=run.id, source_passage_id=passage.id, description="free",
               dc_anchor_id="FX.L3.B", ppsd_dimension="data", status="proposed")
    db_session.add_all([a, b])
    db_session.commit()
    box = asv.scope_signals(db_session, p.id, asv.inbox(db_session, p.id), admin.id)
    assert box["scope"] == "mine" and {s["id"] for s in box["signals"]} == {a.id, b.id}
    assert box["scopes"] == {"mine": 1, "to_assign": 1, "all": 2}
    box = asv.scope_signals(db_session, p.id, asv.inbox(db_session, p.id), admin.id, "to_assign")
    assert [s["id"] for s in box["signals"]] == [b.id]
    other = asv.scope_signals(db_session, p.id, asv.inbox(db_session, p.id), admin.id + 999)
    assert other["scope"] == "all" and len(other["signals"]) == 2


def test_a_run_whose_signals_are_in_a_tension_can_be_deleted(auth_client, db_session):
    """16 Dec 2026: DELETE FROM signals failed on the foreign key of the tensions (run #48)."""
    from core.models import AnalysisRun, Signal, SignalTension
    p, passage, run, admin = _world(db_session, "Run delete")
    other = AnalysisRun(project_id=p.id, launched_by=admin.id, run_number=2)
    db_session.add(other)
    db_session.commit()
    a = Signal(project_id=p.id, analysis_run_id=run.id, source_passage_id=passage.id, description="a", status="validated")
    b = Signal(project_id=p.id, analysis_run_id=other.id, source_passage_id=passage.id, description="b",
               status="validated")
    db_session.add_all([a, b])
    db_session.commit()
    b.supersedes_signal_id = a.id
    db_session.add(SignalTension(project_id=p.id, signal_a_id=a.id, signal_b_id=b.id, dc_anchor_id="X",
                                 status="active"))
    db_session.commit()
    a_id, b_id = a.id, b.id
    r = auth_client.post(f"/projects/{p.id}/documents/analysis/{run.id}/delete", follow_redirects=False)
    assert r.status_code in (302, 303)
    db_session.expire_all()
    db_session.expunge_all()
    assert db_session.query(Signal).filter_by(id=a_id).first() is None
    assert db_session.query(Signal).filter_by(id=b_id).one().supersedes_signal_id is None
    assert db_session.query(SignalTension).filter_by(signal_b_id=b_id).count() == 0


def test_the_backlog_per_holder_shows_the_old_signals(db_session):
    from datetime import timedelta
    from core.models import DOMActivation, DOMNode, Signal
    from core.timeutil import utcnow
    from packages.documents.services import analyst_service as asv
    p, passage, run, admin = _world(db_session, "Flux backlog")
    if db_session.get(DOMNode, "FX.L3.C") is None:
        db_session.add(DOMNode(id="FX.L3.C", level="l3_sub_capability", label_en="C", label_fr="C"))
    db_session.add(DOMActivation(project_id=p.id, dom_node_id="FX.L3.C", active=True, assigned_to=admin.id))
    for days in (1, 10):
        db_session.add(Signal(project_id=p.id, analysis_run_id=run.id, source_passage_id=passage.id, description="x",
                              dc_anchor_id="FX.L3.C", status="proposed", created_at=utcnow() - timedelta(days=days)))
    db_session.add(Signal(project_id=p.id, analysis_run_id=run.id, source_passage_id=passage.id, description="y",
                          dc_anchor_id=None, status="proposed"))
    db_session.commit()
    rows = {r["user_id"]: r for r in asv.backlog_by_holder(db_session, p.id)}
    assert (rows[admin.id]["waiting"], rows[admin.id]["stale"], rows[admin.id]["oldest_days"]) == (2, 1, 10)
    assert rows[None]["waiting"] == 1
    box = asv.scope_signals(db_session, p.id, asv.inbox(db_session, p.id), admin.id)
    assert box["stale"] == 1


def test_a_period_run_leaves_out_what_the_flux_read(db_session):
    """V75-9: no fact counted twice — the documents a flux run read stay in its review."""
    from packages.documents.services import corpus_service
    p, passage, run, admin = _world(db_session, "Flux close")
    mail = _doc(db_session, p, admin.id, "flux.eml")
    _arrived(db_session, p, mail)
    fx.create_flux_run(db_session, p.id, date(2026, 12, 16))
    report = _doc(db_session, p, admin.id, "q4.pdf")
    res = corpus_service.create_corpus_run(db_session, project_id=p.id, launched_by=admin.id,
                                           document_ids=[mail.id, report.id], label="Q4 close")
    assert res["skipped_flux"] == 1 and [d["doc_id"] for d in res["ordered_docs"]] == [report.id]
    only = corpus_service.create_corpus_run(db_session, project_id=p.id, launched_by=admin.id,
                                            document_ids=[mail.id], label="Q4 close")
    assert "already read by a flux run" in only["error"]


def test_the_holder_is_told_of_a_strong_signal_or_a_rupture(db_session, monkeypatch):
    from core.models import DOMActivation, DOMNode, ProjectNotification, Signal, SignalTension
    p, passage, run, admin = _world(db_session, "Flux alerts")
    if db_session.get(DOMNode, "FX.L3.D") is None:
        db_session.add(DOMNode(id="FX.L3.D", level="l3_sub_capability", label_en="D", label_fr="D"))
    db_session.add(DOMActivation(project_id=p.id, dom_node_id="FX.L3.D", active=True, assigned_to=admin.id))
    weak = Signal(project_id=p.id, analysis_run_id=run.id, source_passage_id=passage.id, description="weak",
                  dc_anchor_id="FX.L3.D", status="proposed")
    hit = Signal(project_id=p.id, analysis_run_id=run.id, source_passage_id=passage.id, description="site-wide DQ drop",
                 dc_anchor_id="FX.L3.D", status="proposed")
    db_session.add_all([weak, hit])
    db_session.commit()
    db_session.add(SignalTension(project_id=p.id, signal_a_id=hit.id, signal_b_id=hit.id, dc_anchor_id="FX.L3.D",
                                 status="active", kind="rupture"))
    db_session.commit()
    monkeypatch.setattr(Signal, "is_strong", property(lambda self: False))
    assert fx.notify_holders(db_session, p.id, run.id) == 1
    db_session.commit()
    n = db_session.query(ProjectNotification).filter_by(project_id=p.id, type="flux_alert").one()
    assert n.recipient_id == admin.id and n.object_id == str(hit.id) and "rupture" in n.message
