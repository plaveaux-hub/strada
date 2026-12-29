"""
core/pipeline/vocab_extractor.py — VOCAB-02: Vocabulary extraction from corpus.

Scans document passages from a STRADA project using the configured LLM
(Ollama recommended — zero API cost for this task) and extracts
domain-specific terms that could enrich the anchor_keywords vocabulary.

Public API:
    extract_vocab_candidates(db, project_id, api_key, max_passages, db_settings)
        -> VocabExtractionResult

The result contains candidate terms grouped by category (dc_people,
dc_process, dc_system, dc_data, dc_budget, dc_roadmap, re, bp, cc, bt)
and filtered against the current vocabulary to surface only NEW terms
(the diff that the admin can review and add).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from core.errors import LLMBackendUnavailable

logger = logging.getLogger("strada.vocab_extractor")

# ── Prompt ────────────────────────────────────────────────────────────────────

_EXTRACTION_PROMPT = """\
You are a vocabulary analyst for STRADA, a Data Operating Model (DOM) assessment tool.
Your task: extract domain-specific terms from the passage below that describe
data-related roles, processes, systems, data artefacts, organisational entities,
strategic objectives, business capabilities, or data realizations.

## Categories (use EXACTLY these keys)
- dc_people    : Data roles, governance actors, data citizenship, accountability
- dc_process   : Data governance processes, policies, procedures, standards, SLAs
- dc_system    : Data platforms, tools, databases, pipelines, technical infrastructure
- dc_data      : Data assets, datasets, schemas, quality dimensions, ontologies
- dc_budget    : Data investment, cost, budget, ROI, business case for data
- dc_roadmap   : Data roadmap items, milestones, transformation programmes
- re           : Realizations — programmes, projects, MVPs, change initiatives
- bp           : Business processes that consume or produce data
- cc           : Critical capabilities dependent on data
- bt           : Business targets, strategic ambitions driven by data

## Rules
- Only extract terms that SPECIFICALLY relate to data management or data governance
- Terms must be lowercase, 1-5 words maximum
- Do NOT extract generic business terms (revenue, profit, customer, sales)
- Do NOT extract proper nouns (company names, person names)
- Prefer domain-specific multi-word expressions over single generic words
- Return at most 5 terms per category; omit empty categories

## Passage
{passage}

## Response format — JSON only, no preamble, no markdown:
{{
  "dc_people":  ["term1", "term2"],
  "dc_process": ["term1"],
  "dc_system":  ["term1", "term2", "term3"],
  "dc_data":    [],
  "dc_budget":  [],
  "dc_roadmap": [],
  "re":         [],
  "bp":         [],
  "cc":         [],
  "bt":         []
}}
"""

# Valid output categories
_VALID_CATEGORIES = frozenset([
    "dc_people", "dc_process", "dc_system", "dc_data",
    "dc_budget", "dc_roadmap", "re", "bp", "cc", "bt",
])


# ── Result dataclass ──────────────────────────────────────────────────────────

@dataclass
class VocabExtractionResult:
    project_id:       int
    passages_scanned: int
    passages_skipped: int
    llm_calls:        int
    backend_used:     str

    # All extracted terms by category (raw, before dedup / diff)
    raw_terms: dict[str, list[str]] = field(default_factory=dict)

    # Terms NOT already in the current vocabulary (the useful diff)
    new_terms: dict[str, list[str]] = field(default_factory=dict)

    # Terms already present in current vocabulary
    existing_terms: dict[str, list[str]] = field(default_factory=dict)

    errors: list[str] = field(default_factory=list)

    @property
    def total_new(self) -> int:
        return sum(len(v) for v in self.new_terms.values())

    @property
    def total_raw(self) -> int:
        return sum(len(v) for v in self.raw_terms.values())

    def to_dict(self) -> dict:
        return {
            "project_id":       self.project_id,
            "passages_scanned": self.passages_scanned,
            "passages_skipped": self.passages_skipped,
            "llm_calls":        self.llm_calls,
            "backend_used":     self.backend_used,
            "total_raw":        self.total_raw,
            "total_new":        self.total_new,
            "raw_terms":        self.raw_terms,
            "new_terms":        self.new_terms,
            "existing_terms":   self.existing_terms,
            "errors":           self.errors,
        }


# ── Helpers ───────────────────────────────────────────────────────────────────

def _get_backend_name(db: Session) -> str:
    """Return the LLM backend the calls use ("" when it is uncertain)."""
    from core.pipeline._anthropic import _get_backend_config
    return _get_backend_config(db)["backend"]


def _sample_passages(
    db: Session,
    project_id: int,
    max_passages: int,
    min_length: int = 80,
) -> list[str]:
    """
    Sample passages from the project's document store.

    Filters:
    - Minimum character length (skip very short passages)
    - Content type = text (skip table/diagram/roadmap_visual passages)
    - Stratified by document — sample evenly across docs, not just
      the first document

    Returns list of passage content strings.
    """
    from core.models import DocumentPassage, ProjectDocument

    # Get all validated documents for this project
    doc_ids = [
        r.id for r in db.query(ProjectDocument.id)
        .filter(
            ProjectDocument.project_id == project_id,
            ProjectDocument.status.notin_(["error", "pending"]),
        )
        .all()
    ]

    if not doc_ids:
        return []

    # Passages per document (stratified sampling)
    per_doc = max(1, max_passages // max(len(doc_ids), 1))
    per_doc = min(per_doc, 15)  # cap per document

    selected: list[str] = []
    for doc_id in doc_ids:
        if len(selected) >= max_passages:
            break
        passages = (
            db.query(DocumentPassage.content)
            .filter(
                DocumentPassage.document_id == doc_id,
                DocumentPassage.content_type.in_(["text", None]),
                DocumentPassage.content_quality.in_(["complete", None]),
            )
            .order_by(DocumentPassage.paragraph_index)
            .limit(per_doc * 3)  # over-fetch then filter by length
            .all()
        )
        for (content,) in passages:
            if content and len(content.strip()) >= min_length:
                selected.append(content.strip())
                if len(selected) >= max_passages:
                    break

    return selected[:max_passages]


def _call_llm(
    passage: str,
    api_key: str,
    db: Session,
) -> dict[str, list[str]]:
    """
    Call the configured LLM with the extraction prompt for one passage.
    Returns parsed category→terms dict, or empty dict on failure.
    """
    from core.pipeline._anthropic import llm_call
    from core.ai_json import safe_json_field

    prompt = _EXTRACTION_PROMPT.format(passage=passage[:1200])

    payload = {
        "model":      "llama3",           # Ollama default; ignored for Anthropic
        "max_tokens": 512,
        "messages":   [{"role": "user", "content": prompt}],
    }

    try:
        response = llm_call(payload, api_key=api_key or "", timeout=30.0)
        raw_text = response.get("content", [{}])[0].get("text", "")
        if not raw_text:
            return {}
        result = safe_json_field(raw_text, default={}, expect_type=dict)
        return result if isinstance(result, dict) else {}
    except LLMBackendUnavailable:
        raise
    except Exception as exc:
        logger.warning("vocab_extractor: LLM call failed: %s", exc)
        return {}


def _diff_against_current(
    raw_terms: dict[str, list[str]],
) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """
    Split raw_terms into (new_terms, existing_terms) by comparing
    against the currently loaded vocabulary.

    Returns (new_terms, existing_terms) — both same structure as raw_terms.
    """
    from core.pipeline.vocab_loader import load_entity_keywords

    current_kw = load_entity_keywords()
    new_terms: dict[str, list[str]] = {}
    existing_terms: dict[str, list[str]] = {}

    for cat, terms in raw_terms.items():
        # Build flat set of all existing terms for this category across all langs
        existing_flat: set[str] = set()
        if cat in current_kw:
            for lang_terms in current_kw[cat].values():
                existing_flat.update(t.lower() for t in lang_terms)

        cat_new: list[str] = []
        cat_existing: list[str] = []
        for term in terms:
            t = term.lower().strip()
            if t in existing_flat:
                cat_existing.append(t)
            else:
                cat_new.append(t)

        if cat_new:
            new_terms[cat] = cat_new
        if cat_existing:
            existing_terms[cat] = cat_existing

    return new_terms, existing_terms


# ── Main public function ──────────────────────────────────────────────────────

def extract_vocab_candidates(
    db: Session,
    *,
    project_id: int,
    api_key: str = "",
    max_passages: int = 40,
) -> VocabExtractionResult:
    """
    Extract vocabulary candidates from a project's document corpus.

    Processes up to max_passages passages using the configured LLM
    backend (Ollama recommended — zero API cost).

    Algorithm:
    1. Sample passages stratified across documents
    2. For each passage: call LLM with extraction prompt
    3. Aggregate and deduplicate terms by category
    4. Diff against current vocabulary → surface only NEW terms
    5. Return structured VocabExtractionResult

    Parameters:
        db           : SQLAlchemy session
        project_id   : STRADA project to scan
        api_key      : Anthropic API key (ignored if backend=ollama)
        max_passages : Maximum passages to scan (default 40)

    Returns VocabExtractionResult with new_terms, raw_terms, existing_terms.
    """
    backend = _get_backend_name(db)
    result = VocabExtractionResult(
        project_id=project_id,
        passages_scanned=0,
        passages_skipped=0,
        llm_calls=0,
        backend_used=backend,
    )

    # 1. Sample passages
    passages = _sample_passages(db, project_id, max_passages)

    if not passages:
        result.errors.append(
            "No passages found. Upload and process documents before extracting vocabulary."
        )
        return result

    logger.info(
        "vocab_extractor: project=%d backend=%s passages=%d",
        project_id, backend, len(passages),
    )

    # 2. Process passages — aggregate raw terms
    raw_by_cat: dict[str, set[str]] = {cat: set() for cat in _VALID_CATEGORIES}

    for passage in passages:
        if len(passage.strip()) < 50:
            result.passages_skipped += 1
            continue

        llm_result = _call_llm(passage, api_key, db)
        result.llm_calls += 1
        result.passages_scanned += 1

        for cat, terms in llm_result.items():
            if cat not in _VALID_CATEGORIES:
                continue
            if not isinstance(terms, list):
                continue
            for term in terms:
                if isinstance(term, str) and 2 <= len(term.strip()) <= 60:
                    clean = term.lower().strip()
                    # Basic filter: reject obvious non-data terms
                    if clean and not _is_generic(clean):
                        raw_by_cat[cat].add(clean)

    # 3. Build raw_terms (sorted, non-empty categories only)
    result.raw_terms = {
        cat: sorted(terms)
        for cat, terms in raw_by_cat.items()
        if terms
    }

    # 4. Diff against current vocabulary
    result.new_terms, result.existing_terms = _diff_against_current(result.raw_terms)

    logger.info(
        "vocab_extractor: done — %d passages, %d LLM calls, %d raw terms, %d new",
        result.passages_scanned, result.llm_calls,
        result.total_raw, result.total_new,
    )

    return result


def _is_generic(term: str) -> bool:
    """
    Quick filter: reject obviously generic business / financial terms
    that have no DOM-specific meaning.
    """
    _GENERIC = {
        "revenue", "profit", "loss", "cost", "price", "market", "customer",
        "client", "sales", "product", "service", "company", "business",
        "strategy", "management", "performance", "growth", "target",
        "team", "project", "meeting", "report", "analysis", "review",
        "year", "quarter", "month", "week", "day", "time", "period",
        "number", "amount", "total", "value", "rate", "ratio", "index",
    }
    return term.lower() in _GENERIC


def generate_yaml_patch(new_terms: dict[str, list[str]], lang: str = "en") -> str:
    """
    Generate a YAML snippet for the new terms that can be pasted
    into the vocabulary editor or appended to anchor_keywords.yaml.

    Produces only non-empty categories.
    """
    if not new_terms:
        return "# No new terms to add."

    lines = [
        f"# VOCAB-02 extraction patch — {lang}",
        "# Review, edit, then copy into the Vocabularies editor.",
        "",
    ]
    for cat, terms in sorted(new_terms.items()):
        if not terms:
            continue
        lines.append(f"{cat}:")
        lines.append(f"  {lang}:")
        for t in sorted(terms):
            safe = t.replace('"', '\\"')
            lines.append(f'    - "{safe}"')
        lines.append("")
    return "\n".join(lines)
