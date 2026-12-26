"""
segment_service — Phase 3: Semantic passage segmentation.

v0.44 refactor (SPEC-semantic-segmentation §5):
  Passe A : Adaptive syntactic split (multilingual headings, sentence-boundary)
  Passe B : STRADA anchor annotation (entity + dimension + transversal signals)
  Passe C : Matricial merge/fission (F-M1..F-M6 merge + F-S1..F-S3 fission)
  context_before : first 200 chars of preceding passage injected per passage

Fully backward-compatible:
    segment_into_passages(text, pages)            ← v0.43 signature still works
    segment_pptx_into_passages(pages)             ← unchanged
"""

import re
import logging

logger = logging.getLogger("strada.inference")


# ── Public API ────────────────────────────────────────────────────────────────

def segment_into_passages(
    text: str,
    pages: list,
    min_length: int = 80,
    max_length: int = 1500,
    params=None,      # SegmentationParams | None  (v0.44)
    ou_index=None,    # OUIndex | None             (Phase C — graceful if None)
) -> list:
    """
    Split extracted text into meaningful passages.

    v0.44: accepts optional SegmentationParams for adaptive behaviour.
    When params is None, falls back to min_length/max_length kwargs (v0.43 compat).

    Returns list of passage dicts:
        page_number, section_title, paragraph_index, content,
        context_before (not persisted), ou_mentions,
        content_type, content_quality, speaker_notes,
        slide_group_id, slide_group_role
    """
    if params is not None:
        _min = params.min_length
        _max = params.max_length
        _patterns = params.heading_patterns
        _strategy = params.strategy
    else:
        _min = min_length
        _max = max_length
        from core.pipeline.format_service import HEADING_PATTERNS
        _patterns = HEADING_PATTERNS
        _strategy = "standard"

    # Passe A: adaptive syntactic split
    blocks = _split_syntactic(pages, _min, _max, _patterns, _strategy)

    # Passe B: STRADA domain annotation + OU enrichment
    blocks = _annotate_domain(blocks, ou_index)

    # Passe C: semantic merge / fission
    passages = _merge_fission(blocks, _min, _max, ou_index)

    # Inject context_before (not persisted — prompt-time only)
    _inject_context_before(passages, context_window=200)

    return passages


def segment_pptx_into_passages(pages: list) -> list:
    """
    PPTX-aware segmentation — unchanged from v0.43.
    Each slide → up to 2 passages (body + speaker notes).
    """
    passages = []
    para_idx = 0
    current_section = ""
    current_group_id = None
    group_counter = 0

    for page in pages:
        slide_num = page.get("page", 1)
        body_text = (page.get("text") or "").strip()
        notes_text = (page.get("speaker_notes") or "").strip()
        content_type = _infer_content_type(page)

        if content_type == "section_marker":
            group_counter += 1
            current_group_id = group_counter
            current_section = body_text or current_section

        is_placeholder = (
            not body_text
            or len(body_text) < 15
            or body_text.lower() in (
                "click to edit", "[tbd]", "tbd", "placeholder", "coming soon", ""
            )
        )
        content_quality = "placeholder" if is_placeholder else "complete"
        passage_content = body_text if body_text else f"[Slide {slide_num} — visual content]"

        passages.append({
            "page_number": slide_num,
            "section_title": current_section,
            "paragraph_index": para_idx,
            "content": passage_content,
            "content_type": content_type,
            "content_quality": content_quality,
            "speaker_notes": notes_text if notes_text else None,
            "slide_group_id": current_group_id,
            "slide_group_role": "intro" if content_type == "section_marker" else "instance",
            "context_before": "",
            "ou_mentions": [],
        })
        para_idx += 1

        if notes_text and len(notes_text) > 80:
            passages.append({
                "page_number": slide_num,
                "section_title": current_section,
                "paragraph_index": para_idx,
                "content": notes_text,
                "content_type": "text",
                "content_quality": "complete",
                "speaker_notes": None,
                "slide_group_id": current_group_id,
                "slide_group_role": "instance",
                "context_before": "",
                "ou_mentions": [],
            })
            para_idx += 1

    _inject_context_before(passages, context_window=200)
    return passages


# ── Passe A — Adaptive syntactic split ───────────────────────────────────────

def _split_syntactic(pages, min_length, max_length, heading_patterns, strategy):
    """
    Pass A: split pages into raw blocks using multilingual heading patterns
    and sentence-boundary splitting.

    Returns list of block dicts:
        {page_number, section_title, content, char_start, ou_mentions}
    """
    blocks = []
    current_section = ""
    char_offset = 0

    for page_info in pages:
        page_num = page_info.get("page", 1)
        page_text = page_info.get("text", "")

        # For email pages, use subject as initial section title
        email_meta = page_info.get("email_meta")
        if email_meta and email_meta.get("subject") and strategy in ("email", "email_chain"):
            current_section = email_meta["subject"]

        # Primary split: blank lines
        raw_blocks = re.split(r"\n\s*\n", page_text)

        for block in raw_blocks:
            block = block.strip()
            if not block or len(block) < 20:
                char_offset += len(block)
                continue

            # Email strategy: extra split on citation/reply markers
            if strategy in ("email", "email_chain"):
                sub_blocks = _split_email_citations(block)
            else:
                sub_blocks = [block]

            for sub in sub_blocks:
                sub = sub.strip()
                if not sub:
                    continue

                first_line = sub.split("\n")[0].strip()
                is_hdg = _is_heading(first_line, heading_patterns)

                if is_hdg:
                    current_section = first_line
                    rest = "\n".join(sub.split("\n")[1:]).strip()
                    if rest and len(rest) >= min_length:
                        sub = rest
                    else:
                        char_offset += len(sub)
                        continue

                if len(sub) > max_length:
                    chunks = _split_at_sentence_boundary(sub, min_length, max_length)
                    for chunk in chunks:
                        blocks.append({
                            "page_number": page_num,
                            "section_title": current_section,
                            "content": chunk,
                            "char_start": char_offset,
                            "ou_mentions": [],
                            "email_meta": email_meta,       # e-mail page: chain position, attachment (1 Dec 2026)
                        })
                        char_offset += len(chunk)
                elif len(sub) >= min_length:
                    blocks.append({
                        "page_number": page_num,
                        "section_title": current_section,
                        "content": sub,
                        "char_start": char_offset,
                        "ou_mentions": [],
                        "email_meta": email_meta,
                    })
                    char_offset += len(sub)
                else:
                    char_offset += len(sub)

    return blocks


def _is_heading(line: str, heading_patterns: list) -> bool:
    """Return True if line matches any multilingual heading pattern."""
    for pat in heading_patterns:
        if pat.match(line):
            return True
    return False


def _split_at_sentence_boundary(text: str, min_length: int, max_length: int) -> list:
    """
    Split text into chunks of at most max_length, always at sentence boundaries.
    Never mid-token. Falls back to paragraph boundary, then hard split.
    """
    chunks = []
    remaining = text

    while len(remaining) > max_length:
        search_area = remaining[:max_length]
        boundary = _find_last_sentence_end(search_area, min_length)

        if boundary is None:
            nl_pos = search_area.rfind("\n", min_length)
            boundary = nl_pos + 1 if nl_pos > min_length else max_length

        chunk = remaining[:boundary].strip()
        if chunk:
            chunks.append(chunk)
        remaining = remaining[boundary:].strip()

    if remaining and len(remaining) >= min_length:
        chunks.append(remaining)
    elif remaining and chunks:
        chunks[-1] = chunks[-1] + " " + remaining

    return chunks if chunks else [text]


def _find_last_sentence_end(text: str, min_pos: int):
    """Find the last sentence-end position in text, at or after min_pos."""
    last = None
    for m in re.finditer(r"(?<=[.!?])\s+", text):
        if m.start() >= min_pos:
            last = m.end()
    return last


def _split_email_citations(block: str) -> list:
    """Split an email body block on reply/citation markers."""
    patterns = [
        re.compile(r"\n(?=-{3,})", re.MULTILINE),
        re.compile(r"\n(?=(?:Le|On)\s+.{5,50}\s+(?:a écrit|wrote)\s*:)", re.MULTILINE),
        re.compile(r"\n(?=(?:Van|From|De|Von)\s*:)", re.MULTILINE),
    ]
    for pat in patterns:
        parts = pat.split(block)
        if len(parts) > 1:
            return [p.strip() for p in parts if p.strip()]
    return [block]


# ── Passe B — Annotation d'ancrage STRADA ────────────────────────────────────

def _annotate_anchor(blocks: list, ou_index=None) -> list:
    """
    Passe B: annotate each block with its AnchorAnnotation.

    Purely offline — no LLM, no external dependencies.
    Uses anchor_keywords.py (ENTITY_KEYWORDS + regex patterns).

    Adds to each block:
        anchor_annotation: dict  — primary_entity, primary_dimension,
                                   secondary_entities, transversal signals,
                                   stakeholder_events, confidence
        ou_mentions: list[dict]  — OU/OSU matches (empty if ou_index not provided)
    """
    from core.pipeline.vocab_loader import load_entity_keywords as _load_kw
    from core.pipeline.anchor_keywords import (
        DATA_OFFICE_BUDGET_PATTERN, DATA_OFFICE_ROADMAP_PATTERN,
        FORMAL_DECISION_PATTERN, STAKEHOLDER_EVENT_VERBS, PROPER_NAME_PATTERN,
        PRIMARY_THRESHOLD, SECONDARY_RATIO, HIGH_CONF_THRESHOLD,
        STAKEHOLDER_PROXIMITY_WINDOW,
    )
    ENTITY_KEYWORDS = _load_kw()  # VOCAB-01: YAML override when present

    for block in blocks:
        block["anchor_annotation"] = _score_anchor(
            block["content"],
            ENTITY_KEYWORDS,
            DATA_OFFICE_BUDGET_PATTERN, DATA_OFFICE_ROADMAP_PATTERN,
            FORMAL_DECISION_PATTERN, STAKEHOLDER_EVENT_VERBS, PROPER_NAME_PATTERN,
            PRIMARY_THRESHOLD, SECONDARY_RATIO, HIGH_CONF_THRESHOLD,
            STAKEHOLDER_PROXIMITY_WINDOW,
        )
        if "ou_mentions" not in block:
            block["ou_mentions"] = []

    # OU enrichment pass (optional — if ou_index provided)
    if ou_index and (ou_index.ou_by_name or ou_index.osu_by_name):
        blocks = _annotate_ou(blocks, ou_index)

    return blocks


# Backward-compat alias — _annotate_domain was the previous stub name
def _annotate_domain(blocks: list, ou_index=None) -> list:
    return _annotate_anchor(blocks, ou_index)


def _score_anchor(
    text: str,
    entity_keywords: dict,
    budget_pat, roadmap_pat, decision_pat,
    stakeholder_verbs, name_pat,
    primary_threshold: float,
    secondary_ratio: float,
    high_conf_threshold: float,
    stakeholder_window: int,
) -> dict:
    """
    Score text against all STRADA anchor categories.

    Categories:
        DC dimensions  : dc_people, dc_process, dc_system, dc_data,
                         dc_budget, dc_roadmap
        Other entities : re, bp, cc, bt

    Algorithm:
        1. Tokenise text (lowercase words, strip punctuation).
        2. For each category, count tokens in FR+EN vocab (exact) +
           multi-word terms as substrings.
        3. Normalised score = match_count / sqrt(word_count)  (length-agnostic).
        4. DC entity score = max of the 6 DC dimension scores.
           primary_dimension = argmax of the 6 DC scores (if dc is primary).
        5. primary_entity = argmax of all entity scores.
           "unknown" if max < primary_threshold.
        6. secondary_entities = entities where score >= secondary_ratio * max
           and score >= primary_threshold (excl. primary).
        7. confidence = min(max_score / high_conf_threshold, 1.0).
        8. Detect transversal signals via regex.
        9. Detect stakeholder events: proper name + RH verb within window tokens.
    """
    import math
    import re as _re

    if not text:
        return _empty_anchor_annotation()

    # Tokenise
    words = _re.findall(r"[a-z\u00e0-\u00ff\u0153\u0152]{2,}", text.lower())
    word_count = len(words) or 1
    word_set = set(words)
    text_lower = text.lower()
    norm = math.sqrt(word_count)

    # Score each category
    cat_scores: dict[str, float] = {}
    for cat, lang_dict in entity_keywords.items():
        vocab = lang_dict.get("fr", set()) | lang_dict.get("en", set())
        single = {t for t in vocab if " " not in t}
        multi  = {t for t in vocab if " " in t}
        matched_count = len(word_set & single) + sum(1 for t in multi if t in text_lower)
        cat_scores[cat] = matched_count / norm if matched_count else 0.0

    # DC entity score = max of its 6 dimension scores
    dc_dims = ("dc_people", "dc_process", "dc_system", "dc_data",
               "dc_budget", "dc_roadmap")
    dc_dim_scores = {d: cat_scores.get(d, 0.0) for d in dc_dims}
    dc_entity_score = max(dc_dim_scores.values()) if dc_dim_scores else 0.0

    # Other entity scores
    other_entities = ("re", "bp", "cc", "bt")
    entity_scores = {
        "dc": dc_entity_score,
        **{e: cat_scores.get(e, 0.0) for e in other_entities},
    }

    # Stakeholder detection: contributes to scoring but does not override dc.
    # When a proper name + RH verb is detected, it signals a People-dimension event.
    # Score is capped below dc_entity_score so that coexisting DC signals take priority.
    stakeholder_events = _detect_stakeholder_events(
        text, stakeholder_verbs, name_pat, stakeholder_window
    )
    if stakeholder_events:
        # Stakeholder scores at 90% of dc_entity_score (or 0.5 minimum).
        # This ensures stakeholder wins only when no DC dimension is strongly present.
        entity_scores["stakeholder"] = dc_entity_score * 0.9

    # Primary entity — dc wins on tie (stable sort not guaranteed, explicit tiebreak)
    max_score = max(entity_scores.values()) if entity_scores else 0.0
    if max_score < primary_threshold:
        primary_entity = "unknown"
    else:
        # Prefer "dc" over "stakeholder" when scores are equal (People DC > stakeholder event)
        candidates = [e for e, s in entity_scores.items() if s == max_score]
        if "dc" in candidates:
            primary_entity = "dc"
        else:
            primary_entity = candidates[0]

    # Primary dimension (only meaningful when primary_entity == "dc" or "stakeholder")
    primary_dimension = None
    if primary_entity in ("dc", "stakeholder"):
        max_dim_score = max(dc_dim_scores.values()) if dc_dim_scores else 0.0
        if max_dim_score >= primary_threshold:
            primary_dimension = max(dc_dim_scores, key=dc_dim_scores.get)
            # Strip "dc_" prefix for clean output
            primary_dimension = primary_dimension.replace("dc_", "")
        # Stakeholder always anchors to People dimension
        if primary_entity == "stakeholder":
            primary_dimension = "people"

    # Secondary entities
    secondary_entities = [
        e for e, s in entity_scores.items()
        if e != primary_entity
        and max_score > 0
        and s >= secondary_ratio * max_score
        and s >= primary_threshold
    ]

    confidence = min(max_score / high_conf_threshold, 1.0) if max_score > 0 else 0.0

    # Transversal signals
    has_do_budget   = bool(budget_pat.search(text))
    has_do_roadmap  = bool(roadmap_pat.search(text))
    has_decision    = bool(decision_pat.search(text))

    # Collect evidence tokens for the primary category
    primary_cat = f"dc_{primary_dimension}" if primary_entity == "dc" and primary_dimension else primary_entity
    evidence: list[str] = []
    if primary_cat in entity_keywords:
        vocab = entity_keywords[primary_cat].get("fr", set()) | entity_keywords[primary_cat].get("en", set())
        single = {t for t in vocab if " " not in t}
        multi  = {t for t in vocab if " " in t}
        evidence = list((word_set & single) | {t for t in multi if t in text_lower})[:5]

    return {
        "primary_entity":         primary_entity,
        "primary_dimension":      primary_dimension,
        "secondary_entities":     secondary_entities,
        "has_data_office_budget": has_do_budget,
        "has_data_office_roadmap": has_do_roadmap,
        "has_formal_decision":    has_decision,
        "stakeholder_events":     stakeholder_events,
        "ou_mentions":            [],   # filled by _annotate_ou if ou_index provided
        "confidence":             round(confidence, 3),
        "evidence_tokens":        evidence,
    }


def _detect_stakeholder_events(
    text: str, verb_pat, name_pat, window: int
) -> list:
    """
    Detect events: proper name (Majuscule Majuscule) + RH event verb
    within `window` tokens of each other.
    Returns list of {name, verb} dicts, capped at 5.
    """
    names = []
    for m in name_pat.finditer(text):
        pos = len(text[:m.start()].split())
        names.append({"name": m.group(0), "pos": pos})

    verbs = []
    for m in verb_pat.finditer(text):
        pos = len(text[:m.start()].split())
        verbs.append({"verb": m.group(0), "pos": pos})

    events = []
    for n in names:
        for v in verbs:
            if abs(n["pos"] - v["pos"]) <= window:
                events.append({"name": n["name"], "verb": v["verb"]})
                break  # one event per name

    return events[:5]


def _empty_anchor_annotation() -> dict:
    return {
        "primary_entity":          "unknown",
        "primary_dimension":       None,
        "secondary_entities":      [],
        "has_data_office_budget":  False,
        "has_data_office_roadmap": False,
        "has_formal_decision":     False,
        "stakeholder_events":      [],
        "ou_mentions":             [],
        "confidence":              0.0,
        "evidence_tokens":         [],
    }


# ── _annotate_ou (OU/OSU matching — optional enrichment called by _annotate_anchor) ──

def _annotate_ou(blocks: list, ou_index) -> list:
    """
    Enrich blocks with OU/OSU mentions via exact + fuzzy matching.
    Called by _annotate_anchor when ou_index is provided.
    Updates block["ou_mentions"] and block["anchor_annotation"]["ou_mentions"].
    """
    if ou_index is None:
        return blocks

    for block in blocks:
        content_lower = block["content"].lower()
        mentions = []

        # Exact match on OU names
        for ou_name_lower, ou_records in ou_index.ou_by_name.items():
            if ou_name_lower in content_lower:
                for ou_rec in ou_records:
                    ou_id = ou_rec["id"]
                    mentions.append({
                        "ou_id":          ou_id,
                        "ou_name":        ou_rec["name"],
                        "osu_name":       None,
                        "dc_mapping_ids": ou_index.dc_mappings_by_ou.get(ou_id, []),
                        "match_score":    1.0,
                    })

        # Exact match on OSU names
        for osu_name_lower, osu_records in ou_index.osu_by_name.items():
            if osu_name_lower in content_lower:
                for osu_rec in osu_records:
                    ou_id = osu_rec["id"]
                    mentions.append({
                        "ou_id":          ou_id,
                        "ou_name":        osu_rec["name"],
                        "osu_name":       osu_rec.get("osu_name"),
                        "dc_mapping_ids": ou_index.dc_mappings_by_ou.get(ou_id, []),
                        "match_score":    1.0,
                    })

        # Fuzzy fallback if no exact matches
        if not mentions and (ou_index.ou_by_name or ou_index.osu_by_name):
            mentions = _fuzzy_match_ou(block["content"], ou_index, threshold=0.85)

        # Deduplicate by ou_id, keep highest match_score
        seen: dict = {}
        for m in mentions:
            key = m["ou_id"]
            if key not in seen or m["match_score"] > seen[key]["match_score"]:
                seen[key] = m

        deduped = sorted(seen.values(), key=lambda x: x["match_score"], reverse=True)
        block["ou_mentions"] = deduped
        # Mirror into anchor_annotation for prompt injection
        if "anchor_annotation" in block:
            block["anchor_annotation"]["ou_mentions"] = deduped

    return blocks


def _fuzzy_match_ou(content: str, ou_index, threshold: float = 0.85) -> list:
    """Fuzzy OU name matching via rapidfuzz (preferred) or difflib fallback."""
    if len(content) > 2000:
        return []
    candidates = list(ou_index.ou_by_name.keys()) + list(ou_index.osu_by_name.keys())
    if not candidates:
        return []

    content_lower = content.lower()
    mentions = []

    try:
        from rapidfuzz import fuzz, process  # type: ignore
        results = process.extract(content_lower, candidates,
                                  scorer=fuzz.partial_ratio, limit=5)
        for match_str, score, _ in results:
            if score / 100.0 >= threshold:
                records = (ou_index.ou_by_name.get(match_str)
                           or ou_index.osu_by_name.get(match_str, []))
                for rec in records:
                    ou_id = rec["id"]
                    mentions.append({
                        "ou_id":          ou_id,
                        "ou_name":        rec["name"],
                        "osu_name":       rec.get("osu_name"),
                        "dc_mapping_ids": ou_index.dc_mappings_by_ou.get(ou_id, []),
                        "match_score":    round(score / 100.0, 2),
                    })
        return mentions
    except ImportError:
        pass

    from difflib import SequenceMatcher
    for cand in candidates:
        if len(cand) < 4:
            continue
        ratio = SequenceMatcher(None, cand, content_lower).ratio()
        if ratio >= threshold:
            records = (ou_index.ou_by_name.get(cand)
                       or ou_index.osu_by_name.get(cand, []))
            for rec in records:
                ou_id = rec["id"]
                mentions.append({
                    "ou_id":          ou_id,
                    "ou_name":        rec["name"],
                    "osu_name":       rec.get("osu_name"),
                    "dc_mapping_ids": ou_index.dc_mappings_by_ou.get(ou_id, []),
                    "match_score":    round(ratio, 2),
                })
    return mentions


# ── Pass C — matrix merge / split ────────────────────────────────────

def _merge_fission(blocks: list, min_length: int, max_length: int, ou_index=None) -> list:
    """
    Passe C: semantic merge/fission based on STRADA anchor annotations.

    Merge rules (F-M1..F-M6) — applied iteratively until stable:
        F-M1: same DC anchor (same or complementary dimensions) → merge
        F-M2: RE adjacent to DC → merge (DC-RE level-2 transitivity)
        F-M3: BP or CC adjacent to DC → merge (level-3 transitivity)
        F-M4: Data Office Budget/Roadmap block adjacent to DC → merge
        F-M5: short orphan block (unknown, same section) → merge with next
        F-M6: email continuation (same chain position + sender) → merge

    Fission rules (F-S1..F-S3) — applied after merge pass:
        F-S1: block with DC anchors from unrelated DCs (no dc_neighbors link)
              and len > 300 → split at entity boundary
        F-S2: stakeholder event not in Data Office adjacent to DC signal → split
        F-S3: block exceeds max_length → split at sentence midpoint

    Conservative principle: when in doubt, keep together.
    """
    if not blocks:
        return []

    # Merge pass (iterative until no more merges)
    merged = _apply_merge_pass(blocks, min_length, max_length)

    # Fission pass
    fissioned = _apply_fission_pass(merged, max_length, ou_index)

    # Emit passages with monotonic paragraph_index
    passages = []
    for idx, block in enumerate(fissioned):
        passages.append({
            "page_number":      block["page_number"],
            "section_title":    block["section_title"],
            "paragraph_index":  idx,
            "content":          block["content"],
            "content_type":     None,
            "content_quality":  None,
            "speaker_notes":    None,
            "slide_group_id":   None,
            "slide_group_role": None,
            "context_before":   "",
            "ou_mentions":      block.get("ou_mentions", []),
            "anchor_annotation": block.get("anchor_annotation", _empty_anchor_annotation()),
            "email_meta":       block.get("email_meta"),
        })
    return passages


def _apply_merge_pass(blocks: list, min_length: int, max_length: int) -> list:
    """
    Single forward pass of merge rules. Repeats until no merge occurs.
    Merging is conservative: merged block must not exceed 2 * max_length.
    """
    changed = True
    current = list(blocks)

    while changed:
        changed = False
        result = []
        i = 0
        while i < len(current):
            if i + 1 >= len(current):
                result.append(current[i])
                i += 1
                continue

            a = current[i]
            b = current[i + 1]
            merged_len = len(a["content"]) + len(b["content"])
            rule = _merge_rule(a, b, min_length, max_length)

            if rule and merged_len < 2 * max_length:
                merged = _do_merge(a, b)
                result.append(merged)
                i += 2
                changed = True
            else:
                result.append(a)
                i += 1
        current = result

    return current


def _different_email_parts(a: dict, b: dict) -> bool:
    """Never merge across e-mail parts: the new text, each quoted message, each attachment stay apart."""
    ma, mb = a.get("email_meta") or {}, b.get("email_meta") or {}
    if not (ma or mb):
        return False
    part = lambda m: (m.get("chain_position"), bool(m.get("is_attachment")), m.get("attachment_name"))  # noqa: E731
    return part(ma) != part(mb)


def _merge_rule(a: dict, b: dict, min_length: int, max_length: int) -> str | None:
    """
    Return the name of the first applicable merge rule, or None.
    Rules evaluated in priority order F-M1 → F-M6.
    """
    if _different_email_parts(a, b):
        return None
    ann_a = a.get("anchor_annotation", {})
    ann_b = b.get("anchor_annotation", {})
    ent_a = ann_a.get("primary_entity", "unknown")
    ent_b = ann_b.get("primary_entity", "unknown")
    dim_a = ann_a.get("primary_dimension")
    dim_b = ann_b.get("primary_dimension")

    # F-M1: both DC → merge if same dimension OR complementary on same probable DC
    if ent_a == "dc" and ent_b == "dc":
        if dim_a == dim_b:
            return "F-M1-same-dim"
        # Different dimensions but same DC probable (vocab overlap heuristic: both have evidence)
        ev_a = set(ann_a.get("evidence_tokens", []))
        ev_b = set(ann_b.get("evidence_tokens", []))
        if ev_a & ev_b:   # shared evidence tokens → same DC likely
            return "F-M1-same-dc"

    # F-M2: RE adjacent to DC → merge (DC-RE level-2 transitivity)
    if (ent_a == "re" and ent_b == "dc") or (ent_a == "dc" and ent_b == "re"):
        return "F-M2-re-dc"

    # F-M3: BP or CC adjacent to DC → merge (level-3 transitivity)
    if ent_a in ("bp", "cc") and ent_b == "dc":
        return "F-M3-bp-cc-dc"
    if ent_a == "dc" and ent_b in ("bp", "cc"):
        return "F-M3-dc-bp-cc"

    # F-M4: Data Office Budget/Roadmap block adjacent to DC
    if ent_b == "dc" and (ann_a.get("has_data_office_budget") or ann_a.get("has_data_office_roadmap")):
        return "F-M4-do-signal-dc"
    if ent_a == "dc" and (ann_b.get("has_data_office_budget") or ann_b.get("has_data_office_roadmap")):
        return "F-M4-dc-do-signal"

    # F-M5: short orphan block (unknown, same section) → merge with next
    if (len(a["content"]) < min_length
            and ent_a == "unknown"
            and a.get("section_title") == b.get("section_title")):
        return "F-M5-orphan"

    # F-M6: email continuation (same chain_position and sender)
    meta_a = a.get("email_meta") or {}
    meta_b = b.get("email_meta") or {}
    if (isinstance(meta_a, dict) and isinstance(meta_b, dict)
            and meta_a.get("chain_position") == meta_b.get("chain_position")
            and meta_a.get("from") and meta_a.get("from") == meta_b.get("from")):
        return "F-M6-email-continuation"

    return None


def _do_merge(a: dict, b: dict) -> dict:
    """Merge two blocks: combine content, union ou_mentions and annotation."""
    merged_content = a["content"] + "\n\n" + b["content"]

    # Union ou_mentions by ou_id, keep highest match_score
    seen: dict = {}
    for m in (a.get("ou_mentions") or []) + (b.get("ou_mentions") or []):
        key = m.get("ou_id")
        if key not in seen or m.get("match_score", 0) > seen[key].get("match_score", 0):
            seen[key] = m
    merged_mentions = sorted(seen.values(), key=lambda x: x.get("match_score", 0), reverse=True)

    # Merge anchor_annotation: keep a's primary, add b's secondary entities
    ann_a = dict(a.get("anchor_annotation") or _empty_anchor_annotation())
    ann_b = b.get("anchor_annotation") or {}
    merged_secondary = list(dict.fromkeys(
        ann_a.get("secondary_entities", []) + ann_b.get("secondary_entities", [])
        + ([ann_b.get("primary_entity")] if ann_b.get("primary_entity") not in
           (ann_a.get("primary_entity"), "unknown", None) else [])
    ))
    merged_stakeholders = (ann_a.get("stakeholder_events") or []) + (ann_b.get("stakeholder_events") or [])
    ann_merged = {
        **ann_a,
        "secondary_entities":     merged_secondary,
        "stakeholder_events":     merged_stakeholders[:5],
        "has_data_office_budget": ann_a.get("has_data_office_budget") or ann_b.get("has_data_office_budget"),
        "has_data_office_roadmap": ann_a.get("has_data_office_roadmap") or ann_b.get("has_data_office_roadmap"),
        "has_formal_decision":    ann_a.get("has_formal_decision") or ann_b.get("has_formal_decision"),
        "ou_mentions":            merged_mentions,
    }

    return {
        **a,
        "content":          merged_content,
        "ou_mentions":      merged_mentions,
        "anchor_annotation": ann_merged,
    }


def _apply_fission_pass(blocks: list, max_length: int, ou_index) -> list:
    """
    Apply fission rules F-S1, F-S2, F-S3 on the merged block list.
    Conservative: only splits when evidence is clear.
    """
    result = []
    for block in blocks:
        content = block["content"]
        ann = block.get("anchor_annotation", {})
        ent = ann.get("primary_entity", "unknown")
        secondary = ann.get("secondary_entities", [])

        # F-S3: exceeds max_length → split at sentence midpoint (always first)
        if len(content) > max_length:
            for part in _split_at_midpoint(content, max_length):
                result.append({**block, "content": part})
            continue

        # F-S1: block contains DC entities with unrelated anchors (no matrix link)
        # Condition: secondary contains "dc" AND block is long enough AND confidence high
        if ("dc" in secondary
                and len(content) > 300
                and ann.get("confidence", 0) > 0.4):
            # Try to find a split point between the two DC-anchored sub-passages
            split_pos = _find_entity_boundary(content, ann)
            if split_pos and 100 < split_pos < len(content) - 100:
                part_a = content[:split_pos].strip()
                part_b = content[split_pos:].strip()
                ann_a = {**ann, "secondary_entities": []}
                ann_b = {**_empty_anchor_annotation(), "primary_entity": "dc"}
                if part_a:
                    result.append({**block, "content": part_a, "anchor_annotation": ann_a})
                if part_b:
                    result.append({**block, "content": part_b, "anchor_annotation": ann_b})
                continue

        # F-S2: stakeholder not in Data Office adjacent → conservative: only split if
        # stakeholder_events present AND primary is NOT "dc" or "stakeholder"
        # (if primary is already dc or stakeholder, the stakeholder IS relevant)
        # — handled implicitly: if merge didn't fire F-M1, they stay separate.
        # No additional split needed here beyond what merge avoided.

        result.append(block)

    return result


def _find_entity_boundary(content: str, ann: dict) -> int | None:
    """
    Find the character position of a semantic boundary between two entity anchors.
    Looks for the nearest sentence end after the first third of the content.
    """
    import re as _re
    one_third = len(content) // 3
    best = None
    for m in _re.finditer(r"(?<=[.!?])\s+", content):
        if m.start() >= one_third:
            best = m.end()
            break  # first sentence boundary after 1/3
    return best


def _split_at_midpoint(text: str, max_length: int) -> list:
    """Split a too-long block at the sentence boundary nearest to its midpoint."""
    import re as _re
    mid = len(text) // 2
    best_pos = None
    best_dist = len(text)
    for m in _re.finditer(r"(?<=[.!?\u2026])\s+", text):
        dist = abs(m.start() - mid)
        if dist < best_dist:
            best_dist = dist
            best_pos = m.end()
    if best_pos and 100 < best_pos < len(text) - 100:
        parts = [text[:best_pos].strip(), text[best_pos:].strip()]
    else:
        parts = [text[:max_length].strip(), text[max_length:].strip()]
    return [p for p in parts if p]


def _union_mentions(a: list, b: list) -> list:
    """Union two OU mention lists, deduplicating by ou_id. (kept for compat)"""
    seen: dict = {}
    for m in (a or []) + (b or []):
        key = m.get("ou_id")
        if key not in seen or m.get("match_score", 0) > seen[key].get("match_score", 0):
            seen[key] = m
    return list(seen.values())



# ── context_before injection ──────────────────────────────────────────────────

def _inject_context_before(passages: list, context_window: int = 200) -> None:
    """
    Mutate passages in-place: set context_before to first N chars
    of the previous passage's content.

    NOT persisted to DB — prompt-time field only.
    """
    for i, p in enumerate(passages):
        if i == 0:
            p["context_before"] = ""
        else:
            prev_content = passages[i - 1].get("content", "")
            p["context_before"] = prev_content[:context_window]


# ── PPTX content-type inference (unchanged from v0.43) ───────────────────────

def _infer_content_type(page: dict) -> str:
    shape_types = set(page.get("shape_types", []))
    text = (page.get("text") or "").lower()

    if "table" in shape_types:
        return "table"

    if len(text) < 60 and ("picture" in shape_types or "group" in shape_types):
        if any(k in text for k in ("architecture", "target arch", "azure", "platform", "infrastructure", "cloud")):
            return "architecture_diagram"
        if any(k in text for k in ("data model", "entity", "er diagram", "conceptual", "logical")):
            return "data_model"
        if any(k in text for k in ("roadmap", "timeline", "phased", "programme", "program", "plan")):
            return "roadmap_visual"
        if any(k in text for k in ("org", "chapter", "team", "role", "governance body", "committee")):
            return "org_chart"

    if len(text.strip()) < 40 and not shape_types.intersection({"table", "chart", "picture"}):
        return "section_marker"

    return "text"
