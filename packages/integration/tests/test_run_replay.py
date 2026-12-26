"""V75-1 steps 2, 3 and 5 — run manifest, context snapshot, shadow replays, comparison, promotion, resume and silent
channels (SPEC-arrival-journal-and-replay §5, §6, §4.4)."""
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest

from core.models import (
    AnalysisRun, AnalysisRunManifest, DocumentPassage, IngestionEvent, Project, ProjectDocument, Signal, User,
)
from core.shadow import shadow_visible
from packages.documents.services import corpus_service, replay_service
from packages.documents.services import run_context_service as rcs


def _project(db, name, mail=False):
    user = db.query(User).first()
    p = Project(name=name)
    db.add(p)
    db.commit()
    docs = []
    for i, key in enumerate(("2026-03-01", "2026-01-15", "2026-02-10")):
        d = ProjectDocument(project_id=p.id, uploaded_by=user.id, filename=f"d{i}.{'eml' if mail else 'pdf'}",
                            file_type="eml" if mail else "pdf", title=f"Doc {i}", status="parsed", ingest_key=key)
        db.add(d)
        db.flush()
        for j in range(2):
            db.add(DocumentPassage(document_id=d.id, content=f"Doc {i} passage {j}: data quality controls are weak.",
                                   paragraph_index=j, page_number=1))
        docs.append(d)
    db.commit()
    run = corpus_service.create_corpus_run(db, project_id=p.id, launched_by=user.id,
                                           document_ids=[d.id for d in docs], label="Period")
    db.commit()
    return p, docs, run["run_id"], user


def _fake(direction="degradation"):
    def detect(**kw):
        return [{"description": f"Weak controls ({kw['passage'].id})", "signal_class": "risk", "direction": direction,
                 "ppsd_dimension": "process", "raw_excerpt": kw["passage"].content, "ai_confidence": "medium",
                 "target_level": "DC", "assertion_type": "declarative"}]
    return detect


def _execute(db, p, run_id, detect, context=None):
    with patch("core.inference.detect_node_signals", side_effect=detect), patch("time.sleep"):
        return corpus_service.execute_corpus_run(db, run_id=run_id, project_id=p.id, api_key="k", auto_merge=False,
                                                 context=context)


@pytest.fixture
def ran(auth_client, db_session):
    p, docs, run_id, user = _project(db_session, "Replay world")
    out = _execute(db_session, p, run_id, _fake())
    assert out["status"] == "completed"
    return {"p": p, "docs": docs, "run_id": run_id, "user": user}


def test_the_manifest_fixes_what_was_read_and_in_which_order(db_session, ran):
    m = db_session.get(AnalysisRunManifest, ran["run_id"])
    rows = rcs.manifest_passages(m)
    assert len(rows) == 6 and m.order_rule == "corpus_order" and m.processed == 6
    assert [r[1] for r in rows[::2]] == [d.id for d in ran["docs"]]           # the corpus order
    sigs = db_session.query(Signal).filter(Signal.analysis_run_id == ran["run_id"]).order_by(Signal.id).all()
    assert [s.source_passage_id for s in sigs] == [r[0] for r in rows]       # processing order = manifest order
    assert m.context_hashes and "catalogs" in m.context_hashes


def test_the_snapshot_round_trips(db_session, ran):
    data = rcs.load_snapshot(db_session, ran["run_id"])
    run = db_session.get(AnalysisRun, ran["run_id"])
    live = rcs.LiveContext(db_session, run, record=False)
    assert live.catalogs() == data["catalogs"]
    snap = rcs.SnapshotContext(db_session, ran["run_id"], run)
    assert snap.catalogs() == data["catalogs"] and snap.rejected_signals() == data.get("rejected_signals", [])


def test_an_e_mail_collection_is_read_in_written_order(auth_client, db_session):
    p, docs, run_id, _ = _project(db_session, "Mail order", mail=True)
    _execute(db_session, p, run_id, _fake())
    m = db_session.get(AnalysisRunManifest, run_id)
    order = list(dict.fromkeys(r[1] for r in rcs.manifest_passages(m)))
    assert m.order_rule == "written_asc" and order == [docs[1].id, docs[2].id, docs[0].id]


def test_a_model_replay_is_a_shadow_run_kept_out_of_the_analyses(db_session, ran):
    p = ran["p"]
    replay = replay_service.create_replay(db_session, project_id=p.id, run_id=ran["run_id"], mode="model",
                                          user_id=ran["user"].id)
    assert replay.is_shadow and replay.replay_of_id == ran["run_id"]
    ctx = rcs.SnapshotContext(db_session, ran["run_id"], replay)
    _execute(db_session, p, replay.id, _fake("reinforcement"), context=ctx)
    visible = db_session.query(Signal).filter(Signal.project_id == p.id).count()
    with shadow_visible(db_session):
        shadows = db_session.query(Signal).filter(Signal.analysis_run_id == replay.id).all()
    assert visible == 6 and len(shadows) == 6 and {s.status for s in shadows} == {"shadow"}
    rep = replay_service.compare(db_session, project_id=p.id, run_a=ran["run_id"], run_b=replay.id)
    assert rep["common_passages"] == 6 and rep["both"] == 0 and rep["only_a"] == 6 and rep["only_b"] == 6
    assert rep["b"]["mode"] == "model" and rep["b"]["shadow"]


def test_promotion_creates_one_proposed_signal_in_the_original_run(db_session, ran):
    p = ran["p"]
    replay = replay_service.create_replay(db_session, project_id=p.id, run_id=ran["run_id"], mode="context",
                                          user_id=ran["user"].id)
    _execute(db_session, p, replay.id, _fake("reinforcement"), context=rcs.LiveContext(db_session, replay))
    with shadow_visible(db_session):
        shadow = db_session.query(Signal).filter(Signal.analysis_run_id == replay.id).first()
    copy = replay_service.promote(db_session, project_id=p.id, signal_id=shadow.id)
    assert copy.status == "proposed" and copy.analysis_run_id == ran["run_id"] and copy.promoted_from_id == shadow.id
    assert copy.direction == "reinforcement"
    with pytest.raises(ValueError):
        replay_service.promote(db_session, project_id=p.id, signal_id=shadow.id)
    with pytest.raises(ValueError):
        replay_service.promote(db_session, project_id=p.id, signal_id=copy.id)   # not a shadow signal


def test_a_changed_passage_is_found_before_the_replay(db_session, ran):
    m = db_session.get(AnalysisRunManifest, ran["run_id"])
    pid = rcs.manifest_passages(m)[0][0]
    db_session.get(DocumentPassage, pid).content = "Rewritten since."
    db_session.commit()
    plan = replay_service.plan(db_session, project_id=ran["p"].id, run_id=ran["run_id"])
    assert plan["changed"] == [pid] and plan["passages"] == 6
    replay = replay_service.create_replay(db_session, project_id=ran["p"].id, run_id=ran["run_id"], mode="model",
                                          user_id=ran["user"].id, on_changed="skip")
    assert len(rcs.manifest_passages(db_session.get(AnalysisRunManifest, replay.id))) == 5


def test_a_chronological_replay_reads_in_written_order(db_session, ran):
    replay = replay_service.create_replay(db_session, project_id=ran["p"].id, run_id=ran["run_id"],
                                          mode="chronological", user_id=ran["user"].id)
    m = db_session.get(AnalysisRunManifest, replay.id)
    order = list(dict.fromkeys(r[1] for r in rcs.manifest_passages(m)))
    d = ran["docs"]
    assert m.order_rule == "written_asc" and order == [d[1].id, d[2].id, d[0].id]


def test_an_interrupted_run_resumes_after_its_last_document(auth_client, db_session):
    p, docs, run_id, _ = _project(db_session, "Resume")
    calls = {"n": 0}

    def detect(**kw):
        calls["n"] += 1
        if calls["n"] == 3:                                   # the second document breaks the run
            raise RuntimeError("model crashed")
        return _fake()(**kw)
    with pytest.raises(RuntimeError):
        _execute(db_session, p, run_id, detect)
    db_session.rollback()
    run = db_session.get(AnalysisRun, run_id)
    run.status = "failed"
    db_session.commit()
    assert db_session.get(AnalysisRunManifest, run_id).processed == 2
    with patch("core.inference.detect_node_signals", side_effect=_fake()), patch("time.sleep"):
        out = replay_service.resume(db_session, project_id=p.id, run_id=run_id, api_key="k")
    assert out["status"] == "completed"
    assert db_session.query(Signal).filter(Signal.analysis_run_id == run_id).count() == 6


def test_a_replay_of_a_replay_or_of_a_run_without_manifest_is_refused(db_session, ran):
    user = ran["user"]
    old = AnalysisRun(project_id=ran["p"].id, launched_by=user.id, run_number=99, status="completed")
    db_session.add(old)
    db_session.commit()
    with pytest.raises(ValueError):
        replay_service.create_replay(db_session, project_id=ran["p"].id, run_id=old.id, mode="context", user_id=user.id)


def test_a_channel_quiet_for_longer_than_usual_is_flagged(auth_client, db_session):
    from datetime import date
    from packages.documents.services.arrival_service import silent_channels
    p = Project(name="Silent")
    db_session.add(p)
    db_session.commit()
    start = datetime(2026, 11, 1, 9)
    for i in range(8):                                        # an e-mail every 2 days, then nothing
        db_session.add(IngestionEvent(project_id=p.id, event="received", channel="email_imap",
                                      occurred_at=start + timedelta(days=2 * i)))
    for i in range(3):                                        # too little history to judge
        db_session.add(IngestionEvent(project_id=p.id, event="received", channel="ticket_jira",
                                      occurred_at=start + timedelta(days=i)))
    db_session.commit()
    out = silent_channels(db_session, p.id, today=date(2026, 12, 1))
    assert [c["channel"] for c in out] == ["email_imap"] and out[0]["usual_gap"] == 4
    assert silent_channels(db_session, p.id, today=date(2026, 11, 17)) == []
