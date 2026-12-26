"""Deleting a document deletes what came from it, and nothing that came from another one (25 Dec 2026)."""
import json
import sqlite3

from sqlalchemy import text

from core.models import (AnalysisRun, DocumentPassage, EvidenceLink, ProjectDocument, Project, ScoreProposal, Signal,
                         User)
from packages.documents.services.document_deletion_service import delete_all_documents, delete_document
from packages.integration.tests.test_document_delete_cascade import db, pytestmark  # noqa: F401


def _world(db):
    u = User(username="r", display_name="R", password_hash="x", role="analyst")
    p = Project(name="Rule", tenant_id="default")
    db.add_all([u, p])
    db.flush()
    docs = [ProjectDocument(project_id=p.id, title=t, filename=f"{t}.txt", file_type="txt",
                            uploaded_by=u.id) for t in ("a", "b")]
    db.add_all(docs)
    db.flush()
    pas = [DocumentPassage(document_id=d.id, content=d.title) for d in docs]
    run = AnalysisRun(project_id=p.id, run_number=1, label="r", launched_by=u.id, status="completed",
                      document_ids=json.dumps([d.id for d in docs]))
    db.add_all([*pas, run])
    db.flush()

    def sig(name, i, confirmed, **kw):
        s = Signal(project_id=p.id, analysis_run_id=run.id, source_passage_id=pas[i].id, raw_excerpt=name,
                   description=name, source_document_ids=json.dumps([docs[k].id for k in confirmed]),
                   frequency=len(confirmed), **kw)
        db.add(s)
        db.flush()
        return s
    own, other, both, conf = sig("own", 0, [0]), sig("other", 1, [1]), sig("both", 0, [0, 1]), sig("conf", 1, [1, 0])
    dup = sig("dup", 1, [1], canonical_signal_id=own.id, temporal_status="superseded")
    links = [EvidenceLink(passage_id=x.id, entity_type="node", entity_id="1", source="ai", analysis_run_id=run.id)
             for x in pas]
    db.add_all(links)
    db.flush()

    def prop(ids, status="proposed"):
        x = ScoreProposal(analysis_run_id=run.id, project_id=p.id, matrix_type="bt_cc", source_entity_id="1",
                          target_entity_id="2", proposed_score=2, evidence_link_ids=json.dumps(ids), status=status)
        db.add(x)
        db.flush()
        return x
    a, b = links[0].id, links[1].id
    props = [prop([a]), prop([a, b]), prop([a], "validated"), prop([b])]
    db.commit()
    return p.id, [d.id for d in docs], run.id, dict(own=own.id, other=other.id, both=both.id, conf=conf.id, dup=dup.id), \
        [x.id for x in props], (a, b)


def test_only_what_came_from_the_document_goes(db):  # noqa: F811
    pid, (d1, d2), rid, s, pr, (_a, b) = _world(db)
    delete_document(db, d1, pid)
    db.commit()
    assert db.get(ProjectDocument, d1) is None and db.get(AnalysisRun, rid) is not None
    assert db.get(Signal, s["own"]) is None and db.get(Signal, s["other"]) is not None
    both, conf, dup = (db.get(Signal, s[k]) for k in ("both", "conf", "dup"))
    assert (both.raw_excerpt, both.source_passage_id, both.source_document_ids) == (None, None, json.dumps([d2]))
    assert conf.raw_excerpt == "conf" and json.loads(conf.source_document_ids) == [d2] and conf.frequency == 1
    assert dup.canonical_signal_id is None and dup.temporal_status == "active"
    assert db.get(ScoreProposal, pr[0]) is None and json.loads(db.get(ScoreProposal, pr[1]).evidence_link_ids) == [b]
    assert db.get(ScoreProposal, pr[2]) is not None and db.get(ScoreProposal, pr[3]) is not None
    assert db.execute(text("PRAGMA foreign_key_check")).fetchall() == []
    delete_document(db, d2, pid)               # the last document of the run: the run goes too
    db.commit()
    assert db.get(AnalysisRun, rid) is None and db.query(Signal).count() == 0


def test_delete_all_leaves_nothing_behind(db):  # noqa: F811
    pid, _d, _r, _s, _p, _l = _world(db)
    assert delete_all_documents(db, pid) == 2
    db.commit()
    assert not any(db.query(m).count() for m in (ProjectDocument, DocumentPassage, AnalysisRun, Signal, EvidenceLink,
                                                 ScoreProposal))


def test_the_orphans_are_removed_and_the_rest_is_kept(tmp_path):
    from scripts.clean_orphans import backup, clean, find
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from core.models import Base
    path = str(tmp_path / "o.db")
    eng = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(eng)
    with Session(eng) as s:
        _world(s)
    eng.dispose()
    with sqlite3.connect(path) as c:
        c.execute("DELETE FROM project_documents WHERE title = 'a'")
    assert len(find(sqlite3.connect(path))["document_passages"]) == 1
    copy = backup(path)
    clean(path)
    assert not any(find(sqlite3.connect(path)).values()) and any(find(sqlite3.connect(copy)).values())
    assert sqlite3.connect(path).execute("SELECT count(*) FROM document_passages").fetchone()[0] == 1
