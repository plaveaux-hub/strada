"""
core.pipeline — STRADA Document Intelligence Pipeline (v0.19.6)

Refactored from the monolithic core/inference.py (1626 lines) into
five focused services with clear boundaries:

    extract_service  — text extraction from PDF/DOCX/XLSX/PPTX/TXT
    classify_service — AI document classification & triage
    segment_service  — passage segmentation (generic + PPTX-aware)
    signal_service   — AI signal detection + glossary grounding
    score_service    — evidence extraction + score proposals

core/inference.py preserved as thin shim — zero breaking changes.
"""

from core.pipeline.extract_service import (
    extract_text,
    compute_text_fingerprint,
    check_similarity,
    find_duplicates,
)
from core.pipeline.classify_service import (
    classify_document,
    triage_document,
    CLASSIFICATION_PROMPT,
)
from core.pipeline.segment_service import (
    segment_into_passages,
    segment_pptx_into_passages,
)
from core.pipeline.signal_service import (
    detect_node_signals,
    build_glossary_index,
    build_glossary_collection,
    route_glossary,
    NODE_DETECTION_PROMPT,
)
from core.pipeline.score_service import (
    extract_evidence_for_passage,
    generate_score_proposal,
    execute_analysis_run,
    EVIDENCE_PROMPT,
    SCORING_PROMPT,
    MATRIX_TYPE_LABELS,
)
# LLM access: only the routed entry point is exposed here. The raw provider transport and
# model constant stay private to core.pipeline._anthropic, so no caller reaches a provider
# without the backend routing.
from core.pipeline._anthropic import llm_call

# Names re-exported by this package.
__all__ = [
    "extract_text",
    "compute_text_fingerprint",
    "check_similarity",
    "find_duplicates",
    "classify_document",
    "triage_document",
    "CLASSIFICATION_PROMPT",
    "segment_into_passages",
    "segment_pptx_into_passages",
    "detect_node_signals",
    "build_glossary_index",
    "build_glossary_collection",
    "route_glossary",
    "NODE_DETECTION_PROMPT",
    "extract_evidence_for_passage",
    "generate_score_proposal",
    "execute_analysis_run",
    "EVIDENCE_PROMPT",
    "SCORING_PROMPT",
    "MATRIX_TYPE_LABELS",
    "llm_call",
]
