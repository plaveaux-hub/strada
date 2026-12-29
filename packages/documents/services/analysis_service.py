from core.ai_json import safe_json_field
from core.timeutil import utcnow
"""
Analysis run service — create, execute, list runs, proposals, reviews.

Pure functions: Session in, data out. No HTTP concerns.
AI inference calls are delegated to core.inference.
"""

import json
from typing import Optional

from sqlalchemy.orm import Session

from core.models import (
    ProjectDocument, AnalysisRun, ScoreProposal,
    ProposalReview, Signal, REVIEW_DECISIONS,
)


# ── Analysis Runs ────────────────────────────────

def list_runs(db: Session, *, project_id: int) -> list:
    """List all analysis runs for a project, newest first."""
    return (
        db.query(AnalysisRun)
        .filter(AnalysisRun.project_id == project_id)
        .order_by(AnalysisRun.created_at.desc())
        .all()
    )


def get_run(db: Session, *, run_id: int, project_id: int) -> Optional[AnalysisRun]:
    """Get a single analysis run, verifying project ownership."""
    run = db.get(AnalysisRun, run_id)
    if run and run.project_id == project_id:
        return run
    return None


_FORMER_LABELS = {"Decision conflicts": "__conflict_signals__", "Tickets": "__ticket_signals__"}   # until 25 Dec 2026


def sentinel_run(db: Session, project_id: int, label: str, description: str):
    """The technical run that holds the signals no document produced (tickets, decision conflicts): one per project
    and label. Its author is the project owner, else a project admin, else a STRADA admin. None when there is nobody."""
    from core.models import AnalysisRun, Project, ProjectMember, User
    run = db.query(AnalysisRun).filter(AnalysisRun.project_id == project_id, AnalysisRun.label.in_((label, _FORMER_LABELS.get(label, label)))).first()
    if run is not None:
        run.label = label
        return run
    project = db.get(Project, project_id)
    who = project.owner_id if project is not None else None
    if who is None:
        who = db.query(ProjectMember.user_id).filter(ProjectMember.project_id == project_id,
                                                     ProjectMember.role == "admin").limit(1).scalar()
    if who is None:
        who = db.query(User.id).filter(User.role == "admin").order_by(User.id).limit(1).scalar()
    if who is None:
        return None
    run = AnalysisRun(project_id=project_id, launched_by=who, run_number=0, label=label, description=description,
                      status="completed", document_count=0, passage_count=0, completed_at=utcnow())
    db.add(run)
    db.flush()
    return run


def delete_run(db: Session, run) -> dict:
    """Delete a run with its signals, score proposals and evidence links, and whatever cannot exist without them
    (tensions, reviews...). What only points at them stays and loses the link: a decision case, a causal node, an
    audit entry, a passage. The references are read from the database itself (core.cascade). The caller commits."""
    from core.cascade import delete_object, delete_rows
    from core.models import EvidenceLink
    links = [i for (i,) in db.query(EvidenceLink.id).filter(EvidenceLink.analysis_run_id == run.id)]
    counts = delete_rows(db, EvidenceLink.__tablename__, links)
    counts.update(delete_object(db, run))
    return counts


def create_run(
    db: Session,
    *,
    project_id: int,
    launched_by: int,
    label: str = "",
    description: str = "",
    matrix_type: str = "",
) -> AnalysisRun:
    """Create a new analysis run with corpus snapshot."""
    # Auto-increment run number
    last_run = (
        db.query(AnalysisRun)
        .filter(AnalysisRun.project_id == project_id)
        .order_by(AnalysisRun.run_number.desc())
        .first()
    )
    run_number = (last_run.run_number + 1) if last_run else 1

    # Snapshot current corpus
    docs = (
        db.query(ProjectDocument)
        .filter(ProjectDocument.project_id == project_id)
        .all()
    )
    doc_ids = [d.id for d in docs]
    total_passages = sum(d.passage_count or 0 for d in docs)

    run = AnalysisRun(
        project_id=project_id,
        launched_by=launched_by,
        run_number=run_number,
        label=label or f"Run #{run_number}",
        description=description,
        document_ids=json.dumps(doc_ids),
        document_count=len(doc_ids),
        passage_count=total_passages,
        matrix_type=matrix_type or None,
        status="pending",
    )
    db.add(run)
    db.flush()
    return run


def execute_run(
    db: Session,
    *,
    run_id: int,
    project_id: int,
    api_key: str,
) -> dict:
    """
    Execute an analysis run. Delegates to core.inference.execute_analysis_run().
    Returns result dict with evidence_created, proposals_created, etc.
    """
    run = get_run(db, run_id=run_id, project_id=project_id)
    if not run:
        return {"error": "Run not found"}

    from packages.settings.services.model_pin_service import ModelPinMismatch, guard as _pin_guard
    try:
        _pin_guard(db, project_id)
    except ModelPinMismatch as exc:
        return {"error": str(exc), "model_pin_mismatch": True}

    from core.pipeline._anthropic import unavailable_reason
    reason = unavailable_reason(db, api_key)          # a local engine needs no key
    if reason:
        run.status = "failed"
        run.error_message = reason
        db.commit()                   # background callers close their session: a flush would be lost
        return {"error": reason}

    try:
        from core.inference import execute_analysis_run
        result = execute_analysis_run(db=db, run=run, api_key=api_key)
        db.flush()
        return result
    except Exception as e:
        run.status = "failed"
        run.error_message = str(e)[:500]
        db.flush()
        return {"error": "Analysis failed — check server logs"}


# ── Score Proposals ──────────────────────────────

def list_proposals(db: Session, *, run_id: int, project_id: int) -> Optional[dict]:
    """Get all score proposals for an analysis run."""
    run = get_run(db, run_id=run_id, project_id=project_id)
    if not run:
        return None

    proposals = (
        db.query(ScoreProposal)
        .filter(ScoreProposal.analysis_run_id == run_id)
        .all()
    )

    return {
        "run": {
            "id": run.id,
            "run_number": run.run_number,
            "label": run.label,
            "status": run.status,
            "document_count": run.document_count,
            "score_proposals_created": run.score_proposals_created,
            "signals_created": getattr(run, "signals_created", 0) or 0,
        },
        "proposals": [
            {
                "id": p.id,
                "matrix_type": p.matrix_type,
                "source_entity_id": p.source_entity_id,
                "target_entity_id": p.target_entity_id,
                "proposed_score": p.proposed_score,
                "confidence_level": p.confidence_level,
                "reasoning": p.reasoning,
                "evidence_count": p.evidence_count,
                "status": p.status,
                "final_score": p.final_score,
                "reviews": [
                    {
                        "reviewer_id": r.reviewer_id,
                        "decision": r.decision,
                        "amended_score": r.amended_score,
                        "comment": r.comment,
                    }
                    for r in p.reviews
                ],
            }
            for p in proposals
        ],
    }


def list_signals(db: Session, *, run_id: int, project_id: int) -> Optional[dict]:
    """Get all signals for an analysis run (v0.14)."""
    run = get_run(db, run_id=run_id, project_id=project_id)
    if not run:
        return None

    signals = (
        db.query(Signal)
        .filter(Signal.analysis_run_id == run_id)
        .order_by(Signal.ppsd_dimension, Signal.id)
        .all()
    )

    def _sig(s):
        return {
            "id": s.id,
            "description": s.description,
            "temporality": s.temporality,
            "ppsd_dimension": s.ppsd_dimension,
            "motivation": s.motivation,
            "direction": s.direction,
            "ai_confidence": s.ai_confidence,
            "dc_anchor_id": s.dc_anchor_id,
            "dc_candidates": safe_json_field(s.dc_candidates, default=[], expect_type=list),
            "glossary_terms_matched": safe_json_field(s.glossary_terms_matched, default=[], expect_type=list),
            "action_type": s.action_type,
            "target_level": s.target_level,
            "existing_node_id": s.existing_node_id,
            "existing_node_type": s.existing_node_type,
            "proposed_name": s.proposed_name,
            "proposed_desc": s.proposed_desc,
            "raw_excerpt": s.raw_excerpt,
            "status": s.status,
            "intensity": s.intensity,
            "analyst_note": s.analyst_note,
            "final_name": s.final_name,
            "final_desc": s.final_desc,
            "reviewed_by": s.reviewed_by,
            "reviewed_at": s.reviewed_at.isoformat() if s.reviewed_at else None,
            "created_node_id": s.created_node_id,
            "created_node_type": s.created_node_type,
            "source_passage_id": s.source_passage_id,
            "created_at": s.created_at.isoformat() if s.created_at else None,
        }

    return {
        "run": {
            "id": run.id,
            "run_number": run.run_number,
            "label": run.label,
            "status": run.status,
            "signals_created": getattr(run, "signals_created", 0) or 0,
        },
        "signals": [_sig(s) for s in signals],
    }

def submit_review(
    db: Session,
    *,
    proposal_id: int,
    project_id: int,
    reviewer_id: int,
    decision: str,
    amended_score: int = None,
    comment: str = "",
    additional_notes: str = "",
) -> Optional[dict]:
    """Submit an analyst review on a score proposal."""
    if decision not in REVIEW_DECISIONS:
        return {"error": f"Invalid decision: {decision}"}

    proposal = db.get(ScoreProposal, proposal_id)
    if not proposal or proposal.project_id != project_id:
        return {"error": "Proposal not found"}

    review = ProposalReview(
        proposal_id=proposal_id,
        reviewer_id=reviewer_id,
        decision=decision,
        amended_score=amended_score,
        comment=comment,
        additional_notes=additional_notes,
    )
    db.add(review)

    # Update proposal status
    proposal.status = decision
    if decision == "validated":
        proposal.final_score = proposal.proposed_score
    elif decision == "amended":
        proposal.final_score = amended_score if amended_score is not None else proposal.proposed_score

    db.flush()

    return {
        "status": "ok",
        "proposal_status": proposal.status,
        "final_score": proposal.final_score,
    }
