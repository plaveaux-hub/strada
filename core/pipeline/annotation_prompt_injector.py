"""
core/pipeline/annotation_prompt_injector.py

WP-C — LLM Injection Pipeline.

Central injection engine consumed by all STRADA LLM operations.
Retrieves annotation chunks for a DOM object, formats them by role
with their prompt tag, applies token cap, and returns an injectable
string section — or an expiry notice if all annotations have decayed.

Public API
----------
get_annotation_injection(
    project_id, object_type, object_id, db,
    *,
    max_tokens=800,
    threshold=LLM_WEIGHT_THRESHOLD_DEFAULT,
    include_graph_neighbors=False,
) -> AnnotationInjection

inject_into_prompt(base_prompt: str, injection: AnnotationInjection) -> str

PROMPT TAGS (by role)
---------------------
  context    → [EXPERT CONTEXT — {age}]
  rationale  → [DECISION RATIONALE — {age}]
  constraint → [GOVERNANCE CONSTRAINT — {age}]
  validation → [HUMAN VALIDATION — {age}]

ABSENT CORPUS BEHAVIOUR
-----------------------
  Scenario                              | Injected section
  --------------------------------------|------------------------------------------
  No annotations at all                 | Nothing (no section added)
  Annotations exist, none opt-in        | Nothing (opt-in gate is transparent)
  Opt-in annotations all expired        | [NOTE: Expert annotations exist but have
                                        |   expired — reduce inference confidence.]
  Eligible chunks present               | Formatted chunks, critical first
"""
from __future__ import annotations
from core.timeutil import utcnow

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

logger = logging.getLogger("strada.pipeline.annotation_injector")

# ── Constants ──────────────────────────────────────────────────────────────────

_ROLE_TAGS: dict[str, str] = {
    "context":    "EXPERT CONTEXT",
    "rationale":  "DECISION RATIONALE",
    "constraint": "GOVERNANCE CONSTRAINT",
    "validation": "HUMAN VALIDATION",
}

_DEFAULT_MAX_TOKENS      = 800
_CHARS_PER_TOKEN_APPROX  = 4      # conservative approximation


# ── Result dataclass ───────────────────────────────────────────────────────────

@dataclass
class AnnotationInjection:
    """
    Result of get_annotation_injection().
    Always returned — never raises.
    """
    section:        str  = ""        # formatted string to inject into prompt
    chunk_count:    int  = 0         # number of eligible chunks injected
    has_expired:    bool = False      # True when opt-in annotations exist but decayed
    total_ann:      int  = 0         # total annotations on object (coverage metric)
    eligible:       list = field(default_factory=list)   # the chunks themselves, to merge two objects

    @property
    def is_empty(self) -> bool:
        return not self.section.strip()


# ── Age formatting ─────────────────────────────────────────────────────────────

def _format_age(created_at: Optional[datetime]) -> str:
    if not created_at:
        return "unknown age"
    # Normalise to naive UTC: created_at may be tz-aware (PostgreSQL) or naive
    # (SQLite) depending on backend — subtracting mixed kinds raises TypeError.
    now = utcnow()
    if created_at.tzinfo is not None:
        created_at = created_at.astimezone(timezone.utc).replace(tzinfo=None)
    days = max(0, (now - created_at).days)
    if days < 30:
        return f"{days}d ago"
    months = days // 30
    if months < 12:
        return f"{months}mo ago"
    return f"{months // 12}y ago"


# ── Chunk formatter ────────────────────────────────────────────────────────────

def _format_chunk(chunk, ann_created_at: Optional[datetime] = None) -> str:
    """Format a single AnnotationChunk as a prompt section line."""
    tag  = _ROLE_TAGS.get(chunk.role, "EXPERT CONTEXT")
    age  = _format_age(ann_created_at)
    return f"[{tag} — {age}] {chunk.text.strip()}"


# ── Token budget ───────────────────────────────────────────────────────────────

def _fits_budget(text: str, used_chars: int, max_tokens: int) -> bool:
    return (used_chars + len(text)) <= (max_tokens * _CHARS_PER_TOKEN_APPROX)


# ── Main public API ────────────────────────────────────────────────────────────

def get_annotation_injection(
    project_id:              int,
    object_type:             str,
    object_id:               str,
    db,
    *,
    max_tokens:              int   = _DEFAULT_MAX_TOKENS,
    threshold:               float = None,
    include_graph_neighbors: bool  = False,
) -> AnnotationInjection:
    """
    Build the AnnotationInjection for a given DOM object.

    Steps:
    1. Call get_annotation_corpus() from annotation_service.
    2. Apply token cap (critical chunks first, then by weight desc).
    3. Format each chunk with its role tag and age.
    4. Return AnnotationInjection — never raises.

    Parameters
    ----------
    project_id              : STRADA project ID
    object_type             : DOM object type (node, signal, tension, …)
    object_id               : string ID of the object
    db                      : SQLAlchemy Session
    max_tokens              : hard token cap for the injected section (default 800)
    threshold               : minimum llm_weight for eligibility (default from service)
    include_graph_neighbors : if True, also fetch annotations on parent/child nodes
                              (not implemented in v1 — reserved for future)
    """
    from packages.documents.services.annotation_service import (
        get_annotation_corpus,
        LLM_WEIGHT_THRESHOLD_DEFAULT,
    )

    if threshold is None:
        threshold = LLM_WEIGHT_THRESHOLD_DEFAULT

    result = AnnotationInjection()

    try:
        corpus = get_annotation_corpus(
            project_id=project_id,
            object_type=object_type,
            object_id=str(object_id),
            db=db,
            threshold=threshold,
        )

        result.total_ann  = corpus.total_count
        result.has_expired= corpus.has_expired
        result.eligible   = list(corpus.eligible)

        if corpus.is_empty:
            if corpus.has_expired:
                result.section = (
                    "\n[NOTE: Expert annotations exist for this object but have "
                    "expired due to age — treat inferences with reduced confidence.]\n"
                )
            return result

        # Build prompt lines — corpus.eligible already sorted (critical first, weight desc)
        # F-03: created_at is now carried on each AnnotationChunk — no re-query needed.
        lines: list[str] = []
        used_chars = 0
        budget_chars = max_tokens * _CHARS_PER_TOKEN_APPROX

        for chunk in corpus.eligible:
            line = _format_chunk(chunk, chunk.created_at)
            if used_chars + len(line) > budget_chars:
                logger.debug(
                    "annotation_injector: token cap reached after %d chunks "
                    "(object=%s:%s)", len(lines), object_type, object_id
                )
                break
            lines.append(line)
            used_chars += len(line)

        if lines:
            header = "\n## Expert Annotations (human-verified knowledge)\n"
            result.section      = header + "\n".join(lines) + "\n"
            result.chunk_count  = len(lines)

    except Exception as exc:
        logger.error(
            "annotation_injector: failed for %s:%s — %s",
            object_type, object_id, exc,
        )

    return result


def inject_into_prompt(base_prompt: str, injection: AnnotationInjection) -> str:
    """
    Append the annotation section to an existing prompt string.

    Returns base_prompt unchanged if injection is empty.
    The section is appended before any trailing whitespace/newlines
    to keep the prompt structure clean.
    """
    if injection.is_empty:
        return base_prompt
    return base_prompt.rstrip() + "\n" + injection.section
