"""
core.inference — Backward-compatibility shim (v0.19.6)

This module previously contained the entire STRADA document intelligence
pipeline (1626 lines). It has been refactored into five focused services
under core/pipeline/:

    core/pipeline/extract_service.py  — text extraction
    core/pipeline/classify_service.py — AI classification & triage
    core/pipeline/segment_service.py  — passage segmentation
    core/pipeline/signal_service.py   — signal detection + glossary grounding
    core/pipeline/score_service.py    — evidence extraction + score proposals

This shim re-exports every public symbol so all existing callers
(api/routes/, packages/, tests) continue to work without modification.

DO NOT add new functionality here — add it to the appropriate service module.
"""

# Re-export everything from the new pipeline package
from core.pipeline._anthropic import (      # noqa: F401
    _anthropic_post_with_retry,
    ANTHROPIC_API_URL,
    ANTHROPIC_MODEL,
    llm_call,
)
from core.pipeline.extract_service import (  # noqa: F401
    extract_text,
    compute_text_fingerprint,
    check_similarity,
    find_duplicates,
)
from core.pipeline.classify_service import ( # noqa: F401
    classify_document,
    triage_document,
    CLASSIFICATION_PROMPT,
)
from core.pipeline.segment_service import (  # noqa: F401
    segment_into_passages,
    segment_pptx_into_passages,
    _infer_content_type,
)
from core.pipeline.signal_service import (   # noqa: F401
    detect_node_signals,
    build_glossary_index,
    build_glossary_collection,
    route_glossary,
    NODE_DETECTION_PROMPT,
    classify_chunk_metadata,
    _prefix_fuse,
    METADATA_CLASSIFICATION_PROMPT,
)
from core.pipeline.score_service import (    # noqa: F401
    extract_evidence_for_passage,
    generate_score_proposal,
    execute_analysis_run,
    EVIDENCE_PROMPT,
    SCORING_PROMPT,
    MATRIX_TYPE_LABELS,
)
