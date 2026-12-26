"""
Documents model shim — re-exports ORM classes from core.models.

During migration, all models remain in core/models.py (single source of truth).
This shim provides a clean import path for the documents package.
"""

from core.models import (
    ProjectDocument,
    DocumentPassage,
    EvidenceLink,
    AnalysisRun,
    ScoreProposal,
    ProposalReview,
    Signal,
    DOCUMENT_TYPES,
    DOCUMENT_STATUSES,
)
from core.models import (
    EVIDENCE_ENTITY_TYPES,
    EVIDENCE_SOURCES,
    RUN_STATUSES,
    CONFIDENCE_LEVELS,
    PROPOSAL_STATUSES,
    REVIEW_DECISIONS,
)

__all__ = [
    "ProjectDocument", "DocumentPassage", "EvidenceLink",
    "AnalysisRun", "ScoreProposal", "ProposalReview", "Signal",
    "DOCUMENT_TYPES", "DOCUMENT_STATUSES",
    "EVIDENCE_ENTITY_TYPES", "EVIDENCE_SOURCES",
    "RUN_STATUSES", "CONFIDENCE_LEVELS", "PROPOSAL_STATUSES", "REVIEW_DECISIONS",
]
