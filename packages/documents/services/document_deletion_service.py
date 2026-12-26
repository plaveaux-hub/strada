"""Delete a document with what came from it, and nothing that came from another document (25 December 2026).

Until then, deleting one document erased every signal, score proposal and evidence link of every run that had read it,
whatever document they came from. The rule is now:
  - its passages and evidence links go;
  - a signal read in it goes, unless another document still in the project confirms it: that one stays, without the
    excerpt and the passage of the deleted document;
  - a duplicate merged into a deleted signal takes its place;
  - a score proposal still waiting for an answer goes when no evidence is left; an answered one is a record and stays;
  - a run goes when none of the documents it read is left.
"""
from __future__ import annotations

import json

from sqlalchemy.orm import Session

from core.ai_json import safe_json_field
from core.cascade import ForeignKeyMap, delete_rows
from core.shadow import shadow_visible


def _ids(raw) -> list:
    return [i for i in safe_json_field(raw, default=[], expect_type=list) if isinstance(i, int)]


def _runs(db: Session, doc_id: int, project_id: int) -> tuple:
    """(runs that read the document, those of them with no other document left)."""
    from core.models import AnalysisRun, ProjectDocument
    read = [(i, _ids(raw)) for i, raw in db.query(AnalysisRun.id, AnalysisRun.document_ids)
            .filter(AnalysisRun.project_id == project_id) if doc_id in _ids(raw)]
    if not read:
        return [], []
    left = {i for (i,) in db.query(ProjectDocument.id).filter(ProjectDocument.project_id == project_id)} - {doc_id}
    return [i for i, _ in read], [i for i, docs in read if not left.intersection(docs)]


def _promote_duplicates(db: Session, signal_ids: list) -> None:
    """The first surviving duplicate of a deleted signal becomes the main one; the others follow it."""
    from core.models import Signal
    heads: dict = {}
    for dup in db.query(Signal).filter(Signal.canonical_signal_id.in_(signal_ids),
                                       Signal.id.notin_(signal_ids)).order_by(Signal.id):
        head = heads.setdefault(dup.canonical_signal_id, dup)
        if head is dup:
            dup.canonical_signal_id, dup.temporal_status = None, "active"
        else:
            dup.canonical_signal_id = head.id
            head.frequency = (head.frequency or 1) + 1
            head.source_document_ids = json.dumps(sorted({*_ids(head.source_document_ids),
                                                          *_ids(dup.source_document_ids)}))
    db.flush()


def _signals_to_delete(db: Session, doc_id: int, project_id: int, passage_ids) -> list:
    """Ids of the signals that go; the ones another document confirms are released from this document."""
    from core.models import ProjectDocument, Signal
    gone = []
    for sig in db.query(Signal).filter(Signal.project_id == project_id, Signal.source_passage_id.in_(passage_ids)):
        others = [i for i in _ids(sig.source_document_ids) if i not in (doc_id, sig.source_passage_id)]
        kept = [i for (i,) in db.query(ProjectDocument.id).filter(ProjectDocument.project_id == project_id,
                                                                  ProjectDocument.id.in_(others))] if others else []
        if kept:
            sig.source_passage_id = sig.raw_excerpt = None
            sig.source_document_ids, sig.frequency = json.dumps(kept), max(1, (sig.frequency or 1) - 1)
        else:
            gone.append(sig.id)
    for sig in db.query(Signal).filter(Signal.project_id == project_id, Signal.source_document_ids.like(f"%{doc_id}%"),
                                       Signal.id.notin_(gone)):      # confirmed by this document, read in another
        docs = _ids(sig.source_document_ids)
        if doc_id in docs and len(docs) > 1:
            sig.source_document_ids = json.dumps([i for i in docs if i != doc_id])
            sig.frequency = max(1, (sig.frequency or 1) - 1)
    db.flush()
    return gone


def _proposals_to_delete(db: Session, run_ids: list, link_ids: set) -> list:
    """Waiting score proposals left without evidence; the others lose the deleted evidence from their list."""
    from core.models import ScoreProposal
    gone = []
    if not (run_ids and link_ids):
        return gone
    for p in db.query(ScoreProposal).filter(ScoreProposal.analysis_run_id.in_(run_ids)):
        links = _ids(p.evidence_link_ids)
        left = [i for i in links if i not in link_ids]
        if len(left) == len(links):
            continue
        if not left and p.status == "proposed":
            gone.append(p.id)
        else:
            p.evidence_link_ids = json.dumps(left)
    db.flush()
    return gone


def delete_document(db: Session, doc_id: int, project_id: int, fkmap=None) -> dict:
    """Delete the document by the rule above; {table: rows deleted}. The caller commits."""
    from core import journal
    from core.models import (AnalysisRun, DocumentPassage, EvidenceLink, NodeProposal, ProjectDocument, ScoreProposal,
                             Signal)
    fkmap, counts = fkmap or ForeignKeyMap(db), {}
    run_ids, empty_runs = _runs(db, doc_id, project_id)
    passages = db.query(DocumentPassage.id).filter(DocumentPassage.document_id == doc_id).scalar_subquery()
    links = [i for (i,) in db.query(EvidenceLink.id).filter(EvidenceLink.passage_id.in_(passages))]
    nodes = [i for (i,) in db.query(NodeProposal.id).filter(NodeProposal.source_passage_id.in_(passages))]
    with shadow_visible(db):
        signals = _signals_to_delete(db, doc_id, project_id, passages)
        if signals:
            _promote_duplicates(db, signals)
    proposals = _proposals_to_delete(db, run_ids, set(links))
    if empty_runs:
        links += [i for (i,) in db.query(EvidenceLink.id).filter(EvidenceLink.analysis_run_id.in_(empty_runs))]
    for model, ids in ((Signal, signals), (ScoreProposal, proposals), (NodeProposal, nodes), (EvidenceLink, links)):
        delete_rows(db, model.__tablename__, ids, fkmap, counts)

    gone = db.get(ProjectDocument, doc_id)
    if gone is not None:          # the event outlives the document: its id stays in the detail
        journal.record(db, project_id, "deleted", document_id=doc_id, content_hash=gone.file_hash,
                       detail={"document_id": doc_id})
        db.flush()
        db.expunge(gone)
    delete_rows(db, ProjectDocument.__tablename__, [doc_id], fkmap, counts)
    delete_rows(db, AnalysisRun.__tablename__, empty_runs, fkmap, counts)
    db.expire_all()      # ORM objects loaded before the raw deletes are stale
    return counts


def delete_all_documents(db: Session, project_id: int) -> int:
    """Every document of the project, and every run that read one. The caller commits."""
    from packages.documents.services.analysis_service import delete_run
    from core.models import AnalysisRun, ProjectDocument
    doc_ids = [i for (i,) in db.query(ProjectDocument.id).filter(ProjectDocument.project_id == project_id)]
    known = set(doc_ids)
    for run in db.query(AnalysisRun).filter(AnalysisRun.project_id == project_id).all():
        if known.intersection(_ids(run.document_ids)):
            delete_run(db, run)
    fkmap = ForeignKeyMap(db)          # read the schema once for the whole batch
    for doc_id in doc_ids:
        delete_document(db, doc_id, project_id, fkmap)
    return len(doc_ids)
