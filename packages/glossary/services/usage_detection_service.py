"""
Usage detection service — Semantic Usage Graph engine.

Scans glossary definitions and document passages for cross-references
to glossary terms, creating auto-detected "uses" relations and term mentions.

Key design decisions:
- Only forward direction stored (e.g., "uses"), inverse inferred at query time
- Longest-match-first to avoid partial matches ("Data" vs "Data Governance")
- Confidence threshold from project settings (default 0.8)
- needs_rescan flag set when source content changes
"""
from core.timeutil import utcnow

import json
import re
from typing import Dict, List, Any, Optional, Tuple

from sqlalchemy.orm import Session

from ..models import (
    GlossaryTerm, GlossaryDefinition, GlossaryRelation,
    TermMention,
)


# ── Constants ──

DEFAULT_CONFIDENCE_THRESHOLD = 0.8
MIN_TERM_LENGTH = 3  # Skip very short terms to reduce false positives

# Inverse relation pairs — only forward direction is stored
INVERSE_PAIRS = {
    "broader": "narrower",
    "narrower": "broader",
    "part_of": "has_part",
    "has_part": "part_of",
    "defined_by": "defines",
    "defines": "defined_by",
    "abbreviation_of": "has_abbreviation",
    "has_abbreviation": "abbreviation_of",
    "uses": "used_in",
    "used_in": "uses",
}


# ── Term Index Builder ──

def _build_term_index(
    db: Session,
    *,
    tenant_id: str,
    domains: List[str],
) -> Dict[str, int]:
    """
    Build a lookup index: {normalized_label: term_id}.
    Includes primary terms and aliases (synonyms via principal_term_id).
    Sorted longest-first for greedy matching.
    
    Returns dict sorted by key length descending.
    """
    terms = (
        db.query(GlossaryTerm.id, GlossaryTerm.term, GlossaryTerm.abbreviation)
        .filter(
            GlossaryTerm.tenant_id == tenant_id,
            GlossaryTerm.domain.in_(domains),
            GlossaryTerm.status != "archived",
        )
        .order_by(GlossaryTerm.domain == "DOM", GlossaryTerm.id.desc())      # same label: DOM is read last and wins
        .all()
    )

    index: Dict[str, int] = {}
    for term_id, term_label, abbreviation in terms:
        if term_label and len(term_label) >= MIN_TERM_LENGTH:
            index[term_label.lower().strip()] = term_id
        if abbreviation and len(abbreviation) >= MIN_TERM_LENGTH:
            index[abbreviation.lower().strip()] = term_id

    # Sort longest first for greedy matching
    return dict(sorted(index.items(), key=lambda x: len(x[0]), reverse=True))


def _compile_patterns(index: Dict[str, int]) -> List[Tuple[re.Pattern, str, int]]:
    """
    Compile regex patterns for each term in the index.
    Uses word boundary matching for accuracy.
    Returns list of (pattern, original_label, term_id).
    """
    patterns = []
    for label, term_id in index.items():
        # Escape regex special chars in term label
        escaped = re.escape(label)
        # Word boundary matching — handles hyphenated and multi-word terms
        pattern = re.compile(r'\b' + escaped + r'\b', re.IGNORECASE)
        patterns.append((pattern, label, term_id))
    return patterns


# ── Text Scanning ──

def _scan_text(
    text: str,
    patterns: List[Tuple[re.Pattern, str, int]],
    exclude_term_id: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """
    Scan a text for term matches using pre-compiled patterns.
    Returns list of matches with confidence scores.
    
    Longest-match-first: patterns are already sorted by length.
    Once a region is matched, it's excluded from further matching.
    """
    if not text:
        return []

    text_lower = text.lower()
    matches = []
    matched_spans = []  # (start, end) of already-matched regions

    for pattern, label, term_id in patterns:
        if exclude_term_id and term_id == exclude_term_id:
            continue

        for m in pattern.finditer(text):
            start, end = m.start(), m.end()

            # Check if this span overlaps with any already-matched span
            overlaps = any(
                not (end <= ms or start >= me)
                for ms, me in matched_spans
            )
            if overlaps:
                continue

            matched_spans.append((start, end))

            # Compute confidence
            original_match = text[start:end]
            if original_match == label:
                confidence = 1.0  # Exact case match
            elif original_match.lower() == label.lower():
                confidence = 0.9  # Case-insensitive match
            else:
                confidence = 0.7  # Partial / boundary match

            # Extract context snippet (±50 chars around match)
            ctx_start = max(0, start - 50)
            ctx_end = min(len(text), end + 50)
            snippet = text[ctx_start:ctx_end]
            if ctx_start > 0:
                snippet = "…" + snippet
            if ctx_end < len(text):
                snippet = snippet + "…"

            matches.append({
                "term_id": term_id,
                "matched_label": label,
                "matched_text": original_match,
                "confidence": confidence,
                "context_snippet": snippet,
            })

    return matches


# ── F1: Scan Definitions for "Uses" Relations ──

def scan_definitions_for_usage(
    db: Session,
    *,
    tenant_id: str,
    domains: List[str],
    languages: List[str] = None,
    term_ids: Optional[List[int]] = None,
) -> List[Dict[str, Any]]:
    """
    Scan definition text of terms in the given domains for mentions
    of other terms in the same domain set.

    Returns list of candidate relations (not yet persisted):
    [{source_term_id, target_term_id, relation_type, confidence, match_context, ...}]
    """
    if languages is None:
        languages = ["en", "fr", "nl", "de", "it", "pt", "es"]

    # Build index of all terms in scope
    index = _build_term_index(db, tenant_id=tenant_id, domains=domains)
    patterns = _compile_patterns(index)

    if not patterns:
        return []

    # Query definitions to scan
    q = (
        db.query(GlossaryDefinition)
        .join(GlossaryTerm)
        .filter(
            GlossaryTerm.tenant_id == tenant_id,
            GlossaryTerm.domain.in_(domains),
            GlossaryTerm.status != "archived",
            GlossaryDefinition.language.in_(languages),
        )
    )
    if term_ids:
        q = q.filter(GlossaryTerm.id.in_(term_ids))

    definitions = q.all()

    candidates = []
    seen = set()  # (source_id, target_id) to deduplicate across languages

    for defn in definitions:
        source_term_id = defn.term_id

        # Scan definition text
        matches = _scan_text(defn.definition, patterns, exclude_term_id=source_term_id)

        # Also scan example text if present
        if defn.example:
            matches.extend(_scan_text(defn.example, patterns, exclude_term_id=source_term_id))

        for match in matches:
            target_term_id = match["term_id"]
            pair_key = (source_term_id, target_term_id)

            if pair_key in seen:
                continue
            seen.add(pair_key)

            candidates.append({
                "source_term_id": source_term_id,
                "target_term_id": target_term_id,
                "relation_type": "uses",
                "source_type": "auto_definition",
                "confidence": match["confidence"],
                "match_context": json.dumps({
                    "matched_label": match["matched_label"],
                    "matched_text": match["matched_text"],
                    "snippet": match["context_snippet"],
                    "language": defn.language,
                    "field": "definition",
                }),
            })

    return candidates


# ── F2: Scan Documents for Term Mentions ──

def scan_documents_for_terms(
    db: Session,
    *,
    project_id: int,
    tenant_id: str,
    domains: List[str],
    document_ids: Optional[List[int]] = None,
) -> List[Dict[str, Any]]:
    """
    Scan document passages for glossary term mentions.
    Returns list of candidate mentions (not yet persisted):
    [{term_id, passage_id, match_text, confidence, ...}]
    """
    from core.models import ProjectDocument, DocumentPassage

    # Build term index
    index = _build_term_index(db, tenant_id=tenant_id, domains=domains)
    patterns = _compile_patterns(index)

    if not patterns:
        return []

    # Query passages to scan
    q = (
        db.query(DocumentPassage)
        .join(ProjectDocument)
        .filter(ProjectDocument.project_id == project_id)
    )
    if document_ids:
        q = q.filter(ProjectDocument.id.in_(document_ids))

    passages = q.all()

    candidates = []
    seen = set()  # (term_id, passage_id) for dedup

    for passage in passages:
        matches = _scan_text(passage.content, patterns)

        for match in matches:
            pair_key = (match["term_id"], passage.id)
            if pair_key in seen:
                continue
            seen.add(pair_key)

            candidates.append({
                "term_id": match["term_id"],
                "passage_id": passage.id,
                "document_id": passage.document_id,
                "match_text": match["matched_text"],
                "confidence": match["confidence"],
                "context_snippet": match["context_snippet"],
            })

    return candidates


# ── Persistence: Apply detected relations ──

def apply_usage_relations(
    db: Session,
    candidates: List[Dict[str, Any]],
    *,
    created_by: int = None,
    confidence_threshold: float = DEFAULT_CONFIDENCE_THRESHOLD,
) -> Dict[str, int]:
    """
    Persist auto-detected usage relations above the confidence threshold.
    Skips duplicates (existing relations with same source/target/type).
    
    Returns: {"applied": int, "skipped_low_confidence": int, "skipped_existing": int}
    """
    applied = 0
    skipped_low = 0
    skipped_existing = 0
    now = utcnow()

    for c in candidates:
        if c["confidence"] < confidence_threshold:
            skipped_low += 1
            continue

        # Check for existing relation
        existing = db.query(GlossaryRelation).filter(
            GlossaryRelation.source_term_id == c["source_term_id"],
            GlossaryRelation.target_term_id == c["target_term_id"],
            GlossaryRelation.relation_type == c["relation_type"],
        ).first()

        if existing:
            # Update scan metadata on existing auto relations
            if existing.source != "manual":
                existing.needs_rescan = False
                existing.last_scanned_at = now
                existing.confidence = c["confidence"]
                existing.match_context = c.get("match_context")
            skipped_existing += 1
            continue

        rel = GlossaryRelation(
            source_term_id=c["source_term_id"],
            target_term_id=c["target_term_id"],
            relation_type=c["relation_type"],
            source=c.get("source_type", "auto_definition"),
            confidence=c["confidence"],
            match_context=c.get("match_context"),
            needs_rescan=False,
            last_scanned_at=now,
            created_by=created_by,
        )
        db.add(rel)
        applied += 1

    return {
        "applied": applied,
        "skipped_low_confidence": skipped_low,
        "skipped_existing": skipped_existing,
    }


def apply_term_mentions(
    db: Session,
    candidates: List[Dict[str, Any]],
    *,
    confidence_threshold: float = DEFAULT_CONFIDENCE_THRESHOLD,
) -> Dict[str, int]:
    """
    Persist auto-detected term mentions above the confidence threshold.
    Skips duplicates.
    
    Returns: {"applied": int, "skipped_low_confidence": int, "skipped_existing": int}
    """
    applied = 0
    skipped_low = 0
    skipped_existing = 0

    for c in candidates:
        if c["confidence"] < confidence_threshold:
            skipped_low += 1
            continue

        existing = db.query(TermMention).filter(
            TermMention.term_id == c["term_id"],
            TermMention.passage_id == c["passage_id"],
        ).first()

        if existing:
            existing.needs_rescan = False
            existing.confidence = c["confidence"]
            existing.match_text = c["match_text"]
            skipped_existing += 1
            continue

        mention = TermMention(
            term_id=c["term_id"],
            passage_id=c["passage_id"],
            match_text=c["match_text"],
            confidence=c["confidence"],
            source="auto_scan",
            needs_rescan=False,
        )
        db.add(mention)
        applied += 1

    return {
        "applied": applied,
        "skipped_low_confidence": skipped_low,
        "skipped_existing": skipped_existing,
    }


# ── Cleanup & Rescan ──

def clear_auto_relations(
    db: Session,
    *,
    tenant_id: str,
    domains: List[str],
    source_type: str = None,
) -> int:
    """
    Remove auto-detected relations for terms in the given domains.
    If source_type is specified, only remove that type (e.g., "auto_definition").
    Returns count of removed relations.
    """
    # Get term IDs in scope (subquery avoids join+delete limitation)
    term_ids = [
        r[0] for r in db.query(GlossaryTerm.id).filter(
            GlossaryTerm.tenant_id == tenant_id,
            GlossaryTerm.domain.in_(domains),
        ).all()
    ]
    if not term_ids:
        return 0

    q = db.query(GlossaryRelation).filter(
        GlossaryRelation.source_term_id.in_(term_ids),
        GlossaryRelation.source != "manual",
    )
    if source_type:
        q = q.filter(GlossaryRelation.source == source_type)

    count = q.delete(synchronize_session="fetch")
    return count


def clear_term_mentions(
    db: Session,
    *,
    project_id: int,
    document_ids: Optional[List[int]] = None,
) -> int:
    """
    Remove auto-detected term mentions for a project's documents.
    Returns count of removed mentions.
    """
    from core.models import ProjectDocument, DocumentPassage

    # Get passage IDs in scope via subquery
    doc_q = db.query(ProjectDocument.id).filter(
        ProjectDocument.project_id == project_id,
    )
    if document_ids:
        doc_q = doc_q.filter(ProjectDocument.id.in_(document_ids))

    doc_ids = [r[0] for r in doc_q.all()]
    if not doc_ids:
        return 0

    passage_ids = [
        r[0] for r in db.query(DocumentPassage.id).filter(
            DocumentPassage.document_id.in_(doc_ids),
        ).all()
    ]
    if not passage_ids:
        return 0

    count = db.query(TermMention).filter(
        TermMention.passage_id.in_(passage_ids),
        TermMention.source == "auto_scan",
    ).delete(synchronize_session="fetch")
    return count


def flag_rescan_for_term(db: Session, term_id: int) -> int:
    """
    Set needs_rescan=True on all auto-detected relations involving this term.
    Called when a term's definition changes.
    Returns count of flagged relations.
    """
    count = 0

    # Outgoing relations from this term
    count += (
        db.query(GlossaryRelation)
        .filter(
            GlossaryRelation.source_term_id == term_id,
            GlossaryRelation.source != "manual",
        )
        .update({"needs_rescan": True}, synchronize_session="fetch")
    )

    # Incoming relations to this term
    count += (
        db.query(GlossaryRelation)
        .filter(
            GlossaryRelation.target_term_id == term_id,
            GlossaryRelation.source != "manual",
        )
        .update({"needs_rescan": True}, synchronize_session="fetch")
    )

    # Term mentions
    count += (
        db.query(TermMention)
        .filter(TermMention.term_id == term_id)
        .update({"needs_rescan": True}, synchronize_session="fetch")
    )

    return count


# ── Stats ──

def get_scan_stats(
    db: Session,
    *,
    tenant_id: str,
    domains: List[str],
) -> Dict[str, Any]:
    """
    Get statistics about auto-detected vs manual relations in scope.
    """
    term_ids = [
        r[0] for r in db.query(GlossaryTerm.id).filter(
            GlossaryTerm.tenant_id == tenant_id,
            GlossaryTerm.domain.in_(domains),
        ).all()
    ]
    if not term_ids:
        return {
            "total_relations": 0, "manual": 0,
            "auto_definition": 0, "auto_document": 0, "needs_rescan": 0,
        }

    base_q = db.query(GlossaryRelation).filter(
        GlossaryRelation.source_term_id.in_(term_ids),
    )

    total = base_q.count()
    manual = base_q.filter(GlossaryRelation.source == "manual").count()
    auto_def = base_q.filter(GlossaryRelation.source == "auto_definition").count()
    auto_doc = base_q.filter(GlossaryRelation.source == "auto_document").count()
    needs_rescan = base_q.filter(GlossaryRelation.needs_rescan == True).count()

    return {
        "total_relations": total,
        "manual": manual,
        "auto_definition": auto_def,
        "auto_document": auto_doc,
        "needs_rescan": needs_rescan,
    }


# ── Confidence Threshold Setting ──

def get_confidence_threshold(
    db: Session,
    project_id: int,
) -> float:
    """Get the usage detection confidence threshold for a project."""
    from core.models import AppSettings
    key = f"project:{project_id}:usage_confidence_threshold"
    setting = db.get(AppSettings, (key, "default"))
    if setting:
        try:
            val = float(setting.value)
            return max(0.5, min(1.0, val))
        except (ValueError, TypeError):
            pass
    return DEFAULT_CONFIDENCE_THRESHOLD


def set_confidence_threshold(
    db: Session,
    project_id: int,
    threshold: float,
    user_id: int = None,
) -> float:
    """Set the usage detection confidence threshold for a project."""
    from core.models import set_setting
    threshold = max(0.5, min(1.0, threshold))
    key = f"project:{project_id}:usage_confidence_threshold"
    set_setting(db, key, str(threshold), user_id=user_id)
    return threshold
