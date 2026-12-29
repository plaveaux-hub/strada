"""
classify_service — Phase 1: AI document classification & full triage pipeline.

Responsibilities:
    - classify_document()  : call Anthropic API to classify a document excerpt
    - triage_document()    : orchestrate extraction → classification → segmentation → DB persist
"""
from core.timeutil import utcnow

import re
import logging

from sqlalchemy.orm import Session

from core.ai_json import safe_json_field
from core.pipeline._anthropic import llm_call
from core.errors import LLMBackendUnavailable

# Module-level imports so patch("core.pipeline.classify_service.X") works in tests
from core.pipeline.extract_service import extract_text
from core.pipeline.segment_service import segment_into_passages, segment_pptx_into_passages
from core.pipeline.format_service import detect_format, detect_language, get_segmentation_params

logger = logging.getLogger("strada.inference")


# ── Prompt ────────────────────────────────────────────────────────────────────

CLASSIFICATION_PROMPT = """\
You are a document classifier for an enterprise data management consulting tool called STRADA.

Analyze the following document excerpt and return a JSON object with these fields:
- "document_type": one of: {types}
- "title": a clean, descriptive title for this document (not the filename)
- "language": ISO 639-1 code (e.g., "en", "fr", "de")
- "summary": 2-3 sentence summary of the document's purpose and scope
- "key_topics": list of 3-7 key topics/themes found in the document
- "mentions_data_management": boolean
- "confidence": your confidence in the classification (0.0 to 1.0)

TEMPORAL CONTEXT:
- "document_date": when this document was PRODUCED or APPROVED. Format: "YYYY-MM" > "YYYY-QN" > "YYYY". Null if unknown.
- "coverage_start": start of the period this document COVERS. Null if not applicable.
- "coverage_end": end of the period this document covers. Null if unknown.
  A period written in the title or the text counts (e.g. "plan for 2023-2026" covers 2023 to 2026).

PROVENANCE (only when the document states it; otherwise null — never guess):
- "produced_by": the organisational unit or the person named as producing or owning the document
  (e.g. "Human Resources Department", "Finance Division", "Jane Smith").
- "version": the version written in the document (e.g. "v2.1", "Version 3").

Return ONLY valid JSON, no markdown, no preamble.

Document excerpt (first 3000 characters):
---
{excerpt}
---"""


# ── Public API ────────────────────────────────────────────────────────────────

def classify_document(
    text: str,
    api_key: str,
    filename: str = "",
) -> dict:
    """
    Classify a document via the Anthropic API.

    Returns:
        {document_type, title, language, summary, key_topics,
         mentions_data_management, document_date, coverage_start,
         coverage_end, confidence, error}
    """
    from core.models import DOCUMENT_TYPES

    excerpt = text[:3000].strip()
    if not excerpt:
        return {"error": "No text content to classify", "document_type": "other"}

    type_list = ", ".join(DOCUMENT_TYPES)
    prompt = CLASSIFICATION_PROMPT.format(types=type_list, excerpt=excerpt)
    if filename:
        prompt += f"\n\nOriginal filename: {filename}"

    try:
        data = llm_call(
            payload={
                "max_tokens": 600,
                "messages":   [{"role": "user", "content": prompt}],
            },
            api_key=api_key,
            timeout=30.0,
        )
        raw    = _clean_json(data.get("content", [{}])[0].get("text", ""))
        result = safe_json_field(raw, default={}, expect_type=dict)
        if not result:
            result = {}
        result["error"] = None

        if not result.get("document_type"):
            result["document_type"] = "strategic_document"

        for field in ("document_date", "coverage_start", "coverage_end"):
            val = result.get(field)
            result[field] = (str(val).strip()[:20] or None) if val is not None else None
        for field, limit in (("produced_by", 200), ("version", 30)):
            val = result.get(field)
            result[field] = (" ".join(str(val).split())[:limit] or None) if isinstance(val, str) else None

        return result

    except LLMBackendUnavailable as e:
        logger.warning("classify_document: %s", e)
        return {"error": str(e), "document_type": "other"}
    except Exception as e:
        logger.warning("classify_document failed: %s", e)
        return {"error": "Document classification failed", "document_type": "other"}


# ── Re-parsing: what depends on a document's passages ─────────────────────────
#
# Re-parsing replaces the passages. Everything built on them goes with them — signals, their
# revisions/tensions/stakeholder links, node proposals, evidence, term mentions and the decision
# cases grounded on those signals. Because that destroys analyst work, the caller must confirm
# (``cascade=True``) once it has shown ``reparse_impact`` to the user.

# Nullable references that still mean "derived from": the referencing row is deleted too — signals
# and node proposals extracted from a passage, decision cases grounded on a signal. Every other
# nullable reference is a provenance link on an otherwise valid object: it is cleared, not deleted.
_CASCADE_NULLABLE = {("signals", "source_passage_id"), ("node_proposals", "source_passage_id"),
                     ("decision_cases", "signal_id")}

_LABELS = {
    "document_passages": "passages", "evidence_links": "evidence links", "term_mentions": "term mentions",
    "node_proposals": "node proposals", "signals": "signals", "signal_revisions": "signal revisions",
    "signal_tensions": "signal tensions", "signal_stakeholder_links": "signal–stakeholder links",
    "decision_cases": "decision cases",
}


def _label(table: str) -> str:
    return _LABELS.get(table, table.replace("_", " "))


class ReparseBlocked(Exception):
    """Results depend on the document's passages; deleting them needs an explicit confirmation."""

    def __init__(self, impact: dict):
        self.impact = impact
        self.dependents = impact["blocking"]
        super().__init__(
            "This document already feeds analysis results ("
            + ", ".join(f"{n} {k.replace('_', ' ')}" for k, n in impact["blocking"].items() if n)
            + "). Re-parsing deletes them. Confirm to proceed."
        )


def _chunks(values, size=400):
    values = list(values)
    for i in range(0, len(values), size):
        yield values[i:i + size]


def _fk_graph(db: Session) -> tuple:
    """
    Foreign keys of the LIVE database (not the ORM models: migrations add references the models
    do not declare). Returns ({parent_table: [(child Table, child Column)]}, {name: Table}).
    """
    from sqlalchemy import MetaData, Table, inspect

    # The session's own connection, not the engine: reflecting on a second pooled connection resets
    # the transaction when that connection is returned to a single-connection pool (in-memory
    # SQLite), which silently discarded the changes already flushed on the document.
    bind = db.connection()
    insp = inspect(bind)
    meta = MetaData()
    tables: dict = {}

    def table(name):
        if name not in tables:
            tables[name] = Table(name, meta, autoload_with=bind)
        return tables[name]

    refs: dict = {}
    for name in insp.get_table_names():
        for fk in insp.get_foreign_keys(name):
            if len(fk["constrained_columns"]) != 1 or not fk.get("referred_table"):
                continue
            child = table(name)
            refs.setdefault(fk["referred_table"], []).append((child, child.c[fk["constrained_columns"][0]]))
    # Also the references declared by the ORM models: a logical dependency (e.g. a decision case
    # grounded on a signal) must be followed even if the live database lacks the constraint.
    from core.database import Base
    existing = set(insp.get_table_names())
    for md_table in Base.metadata.tables.values():
        if md_table.name not in existing:
            continue
        for fk in md_table.foreign_keys:
            parent = fk.column.table.name
            if parent not in existing:
                continue
            child = table(md_table.name)
            if fk.parent.name not in child.c:
                continue
            col = child.c[fk.parent.name]
            if not any(c.name == child.name and k.name == col.name for c, k in refs.get(parent, [])):
                refs.setdefault(parent, []).append((child, col))
    table("document_passages")
    return refs, tables


def _plan(db: Session, doc_id: int) -> dict:
    """Walk the foreign-key graph below the document's passages (nothing is modified)."""
    from sqlalchemy import select
    from core.models import DocumentPassage

    refs, tables = _fk_graph(db)
    root = [i for (i,) in db.query(DocumentPassage.id).filter(DocumentPassage.document_id == doc_id)]
    delete: dict = {"document_passages": set(root)}
    leaves: list = []                                      # children without a single-column key: delete by FK value
    frontier = {"document_passages": set(root)}
    while frontier:
        nxt: dict = {}
        for parent, ids in frontier.items():
            for child, col in refs.get(parent, []):
                if col.nullable and (child.name, col.name) not in _CASCADE_NULLABLE:
                    continue                               # cleared, not deleted
                if not ids:
                    continue
                if len(child.primary_key.columns) != 1:
                    leaves.append((child, col, set(ids)))
                    continue
                pk = list(child.primary_key.columns)[0]
                found = set()
                for part in _chunks(ids):
                    found |= {r[0] for r in db.execute(select(pk).where(col.in_(part)))}
                new = found - delete.get(child.name, set())
                if new:
                    delete.setdefault(child.name, set()).update(new)
                    nxt.setdefault(child.name, set()).update(new)
        frontier = nxt
    return {"delete": delete, "refs": refs, "tables": tables, "leaves": leaves}


def reparse_impact(db: Session, doc_id: int) -> dict:
    """What re-parsing would destroy, for the confirmation screen."""
    from core.models import DocumentPassage, EvidenceLink, NodeProposal, Signal
    from sqlalchemy import func, select

    plan = _plan(db, doc_id)
    # a select() (not a .subquery()) is what IN () expects; a subquery is coerced with a warning
    ids = select(DocumentPassage.id).where(DocumentPassage.document_id == doc_id)
    blocking = {
        "signals": db.query(Signal).filter(Signal.source_passage_id.in_(ids)).count(),
        "node_proposals": db.query(NodeProposal).filter(NodeProposal.source_passage_id.in_(ids)).count(),
        "analyst_evidence": db.query(EvidenceLink).filter(
            EvidenceLink.passage_id.in_(ids), EvidenceLink.source != "ai_extracted").count(),
    }
    deleted = {_label(t): len(v) for t, v in plan["delete"].items() if v and t != "document_passages"}
    unlinked: dict = {}
    for parent, parent_ids in plan["delete"].items():
        for child, col in plan["refs"].get(parent, []):
            if col.nullable and (child.name, col.name) not in _CASCADE_NULLABLE and child.name != "document_passages":
                n = 0
                for part in _chunks(parent_ids):
                    n += db.execute(select(func.count()).select_from(child).where(
                        col.in_(part), child.c[list(child.primary_key.columns)[0].name].notin_(
                            plan["delete"].get(child.name, set())) if len(child.primary_key.columns) == 1 else True
                    )).scalar() or 0
                if n:
                    unlinked[f"{_label(child.name)} ({col.name})"] = unlinked.get(f"{_label(child.name)} ({col.name})", 0) + n
    return {"has_results": any(blocking.values()), "blocking": blocking, "deleted": deleted, "unlinked": unlinked,
            "passages": len(plan["delete"]["document_passages"])}


# Annotations are attached by (object_type, object_id) — no foreign key — so they survive the cascade
# but would point at objects that no longer exist. They are re-anchored on the document instead.
_ANNOTATION_TYPES = {
    "document_passages": ("passage",), "signals": ("signal",), "signal_tensions": ("tension",),
    "decision_cases": ("decision_case", "decision"), "node_proposals": ("node_proposal",),
}


def _clip(text, n=160) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def reanchor_annotations(db: Session, doc_id: int, plan: dict = None) -> list:
    """
    Keep the analysts' annotations when the objects they were attached to are about to be deleted.

    Annotations on a passage, signal, tension or decision case of this document are moved to the
    document itself (where corpus runs still inject them as context). The label records where each
    came from, and they are flagged stale so they stand out for review. Replies follow their thread.
    Returns the moves (old and new anchor) for the archive.
    """
    from core.models import DecisionCase, DocumentPassage, Signal, WorkAnnotation

    plan = plan or _plan(db, doc_id)

    def origin(table, ids):
        if table == "document_passages":
            rows = db.query(DocumentPassage).filter(DocumentPassage.id.in_(ids)).all()
            out = {}
            for r in rows:
                where = " · ".join(b for b in (f"p.{r.page_number}" if r.page_number else "", _clip(r.section_title, 50)) if b)
                out[r.id] = f"{where + ' — ' if where else ''}“{_clip(r.content, 110)}”"
            return out
        if table == "signals":
            return {r.id: _clip(r.description, 140) for r in db.query(Signal).filter(Signal.id.in_(ids))}
        if table == "decision_cases":
            return {r.id: _clip(r.title, 140) for r in db.query(DecisionCase).filter(DecisionCase.id.in_(ids))}
        return {}

    moves: list = []
    for table, types in _ANNOTATION_TYPES.items():
        ids = sorted(plan["delete"].get(table, ()))
        if not ids:
            continue
        labels = origin(table, ids)
        kind = types[0].replace("_", " ")
        for part in _chunks([str(i) for i in ids]):
            for ann in db.query(WorkAnnotation).filter(WorkAnnotation.object_type.in_(types),
                                                       WorkAnnotation.object_id.in_(part)).all():
                old_id = ann.object_id
                moves.append({"annotation_id": ann.id, "from_type": ann.object_type, "from_id": old_id,
                              "from_label": ann.object_label, "to_type": "document", "to_id": str(doc_id)})
                text = labels.get(int(old_id), "")
                ann.object_label = _clip(f"was on {kind} #{old_id}{': ' + text if text else ''} (document re-parsed)", 480)
                ann.object_type, ann.object_id = "document", str(doc_id)
                ann.stale, ann.stale_since = True, utcnow()
    if moves:
        db.flush()
    return moves



def clear_passages(db: Session, doc_id: int, cascade: bool = False) -> int:
    """
    Delete a document's passages and everything built on them, without breaking foreign keys.

    If signals, node proposals or analyst-tagged evidence depend on the passages and ``cascade`` is
    False, raises ReparseBlocked (carrying the impact) and deletes nothing.
    """
    impact = reparse_impact(db, doc_id)
    if impact["has_results"] and not cascade:
        raise ReparseBlocked(impact)
    plan = _plan(db, doc_id)
    if not plan["delete"]["document_passages"]:
        return 0
    db.flush()
    reanchor_annotations(db, doc_id, plan)          # analysts' annotations are never lost

    # 1. Clear nullable references into the rows being deleted (also breaks reference cycles).
    for parent, ids in plan["delete"].items():
        for child, col in plan["refs"].get(parent, []):
            if col.nullable and ids:
                for part in _chunks(ids):
                    db.execute(child.update().where(col.in_(part)).values({col.name: None}))

    # 2a. Rows of tables without a single-column key that point at deleted rows.
    for child, col, ids in plan["leaves"]:
        for part in _chunks(ids):
            db.execute(child.delete().where(col.in_(part)))

    # 2b. Delete children before parents (order of the non-nullable foreign keys).
    names = list(plan["delete"])
    deps = {n: set() for n in names}                      # n must be deleted after every table in deps[n]
    for parent in names:
        for child, col in plan["refs"].get(parent, []):
            if child.name in deps and child.name != parent and not col.nullable:
                deps[parent].add(child.name)
    done: list = []
    pending = list(names)
    while pending:
        ready = [n for n in pending if deps[n] <= set(done)]
        if not ready:
            ready = [pending[0]]
        for n in ready:
            done.append(n); pending.remove(n)
    for name in done:
        table, ids = plan["tables"][name], plan["delete"][name]
        pk = list(table.primary_key.columns)[0]
        for part in _chunks(ids):
            db.execute(table.delete().where(pk.in_(part)))
    db.expire_all()
    return len(plan["delete"]["document_passages"])


def triage_document(
    db: Session,
    doc,
    filepath: str,
    api_key: str = None,
    cascade_results: bool = False,
    defer_metadata: bool = False,
) -> dict:
    """
    Full Phase 1 + Phase 2 pipeline for a single document.

    ``defer_metadata``: skip the per-document DOM metadata call; the background ingestion classifies the
    passages of many documents together, ten per call (1 Dec 2026).

    ``cascade_results``: when re-parsing a document whose passages feed signals, proposals or
    analyst evidence, delete them (and what hangs off them). Without it ReparseBlocked is raised.

    Uses module-level `extract_text`, `segment_into_passages`,
    `segment_pptx_into_passages` so they can be patched in tests.
    """
    from core.models import DocumentPassage
    from packages.settings.services.model_pin_service import guard as _pin_guard
    _pin_guard(db, doc.project_id)      # pins the project's models on first use

    result = {
        "status":           "ok",
        "passages_created": 0,
        "classification":   None,
        "duplicates":       [],
        "error":            None,
    }

    # ── Step 0 (v0.44): Format + language detection ──────────────────────────
    import os as _os
    format_info = detect_format(filepath, doc.file_type or "")

    # ── Step 1: Extract ───────────────────────────────────────────────────────
    # Mark as parsing — best-effort flush (SQLite WAL may be briefly locked
    # by a scheduler thread; we don't want this to abort the entire triage).
    doc.status = "parsing"
    try:
        # commit, not flush: a flushed write keeps SQLite's write lock for the whole parse and the
        # LLM classification below (minutes on a local model) and locks every other user out
        db.commit()
    except Exception as _flush_err:
        logger.warning(
            "triage_document: db.flush() failed for doc %s (status=parsing): %s — continuing",
            doc.id, _flush_err,
        )
        try:
            db.rollback()
        except Exception as e:
                    logger.debug("triage_document: flush failed (non-fatal): %s", e)
                    try: db.rollback()
                    except Exception as _exc:
                        logging.getLogger(__name__).debug("ignored: %s", _exc)

    if not _os.path.exists(filepath):
        logger.error("triage_document: file not found on disk: %s", filepath)
        doc.status      = "error"
        doc.parse_error = f"File not found: {_os.path.basename(filepath)}"
        db.flush()
        result.update(status="error", error=doc.parse_error)
        return result

    extraction = extract_text(filepath, format_info.format or doc.file_type or "txt")
    if extraction.get("error"):
        logger.error(
            "triage_document: extract_text FAILED for %s (format=%s file_type=%s): %s",
            filepath, format_info.format, doc.file_type, extraction["error"]
        )
        doc.status      = "error"
        doc.parse_error = extraction["error"]
        db.flush()
        result.update(status="error", error=extraction["error"])
        return result

    raw_text = extraction["text"]
    pages    = extraction["pages"]

    if not raw_text.strip():
        logger.error(
            "triage_document: no text extracted from %s (format=%s, file_size=%s)",
            filepath, format_info.format,
            _os.path.getsize(filepath) if _os.path.exists(filepath) else "?",
        )
        doc.status      = "error"
        doc.parse_error = "No text content could be extracted"
        db.flush()
        result.update(status="error", error="No text content")
        return result

    # ── Step 2: Classify ──────────────────────────────────────────────────────
    db.commit()                       # never wait on the LLM while holding the write lock
    # E-mails (1 Dec 2026): headers give title, date and author — no LLM call; automatic messages are set aside
    from packages.documents.services import mail_triage_service as _mail
    _mail_meta, _automatic = _mail.prepare(db, doc, pages)
    if _mail_meta or api_key:
        classification       = (_mail.header_classification(_mail_meta, pages) if _mail_meta
                                else classify_document(raw_text, api_key, doc.filename))
        result["classification"] = classification
        if not classification.get("error"):
            _apply_classification(doc, filepath, classification)

    # ── Step 2b: Metadata hints (file properties, title, content) for the fields still empty ──
    try:
        import json as _json_hints
        from packages.documents.services.metadata_hints_service import apply_hints, compute_hints
        _hints = compute_hints(db, doc, filepath, result.get("classification") or {})
        if apply_hints(doc, _hints):
            doc.metadata_hints = _json_hints.dumps({k: v["source"] for k, v in _hints.items()})
        # People named in the metadata (producer, file author, last editor) join the stakeholders
        from packages.documents.services.metadata_hints_service import file_properties, register_people
        _props = file_properties(filepath)
        _new_people = register_people(db, doc, [doc.produced_by, _props.get("author"), _props.get("last_modified_by")])
        if _new_people:
            result["stakeholders_added"] = [s.full_name for s in _new_people]
            logger.info("triage_document: doc %s — %d stakeholder(s) added from metadata: %s",
                        doc.id, len(_new_people), ", ".join(s.full_name for s in _new_people))
    except Exception as _hint_err:          # a hint never blocks the triage
        logger.warning("triage_document: metadata hints skipped for doc %s: %s", doc.id, _hint_err)

    # ── Step 0b (v0.44): Language detection (now that raw_text is available) ──
    lang_info = detect_language(raw_text[:3000])
    if not doc.language:
        doc.language = lang_info.primary[:10]

    # ── Step 3: Segment (v0.44: adaptive params) ──────────────────────────────
    is_pptx  = format_info.format in ("pptx", "ppt") or (doc.file_type or "").lower() in ("pptx", "ppt")
    if is_pptx:
        passages = segment_pptx_into_passages(pages)
    else:
        seg_params = get_segmentation_params(
            format_info, lang_info, doc.document_type or "other"
        )
        passages = segment_into_passages(raw_text, pages, params=seg_params)

    # ── Step 4: Persist ───────────────────────────────────────────────────────
    clear_passages(db, doc.id, cascade=cascade_results)

    import json as _json_persist
    for p in passages:
        # ou_mentions — persist as JSON (context_before is NOT persisted)
        ou_mentions_json = None
        if p.get("ou_mentions"):
            try:
                ou_mentions_json = _json_persist.dumps(p["ou_mentions"], ensure_ascii=False)
            except Exception as _exc:  # noqa: silent — intentional fallback
                logging.getLogger(__name__).debug("ignored: %s", _exc)
        # email_meta — from EML page dict
        email_meta_raw = p.get("email_meta")
        email_meta_json = None
        if email_meta_raw:
            try:
                email_meta_json = _json_persist.dumps(email_meta_raw, ensure_ascii=False)
            except Exception as _exc:  # noqa: silent — intentional fallback
                logging.getLogger(__name__).debug("ignored: %s", _exc)
        email_chain_pos = None
        if email_meta_raw:
            email_chain_pos = email_meta_raw.get("chain_position")

        # anchor_annotation — JSON from Passe B
        anchor_ann_raw = p.get("anchor_annotation")
        anchor_ann_json = None
        if anchor_ann_raw:
            try:
                anchor_ann_json = _json_persist.dumps(anchor_ann_raw, ensure_ascii=False)
            except Exception as _exc:  # noqa: silent — intentional fallback
                logging.getLogger(__name__).debug("ignored: %s", _exc)
        db.add(DocumentPassage(
            document_id          = doc.id,
            page_number          = p.get("page_number"),
            section_title        = p.get("section_title", ""),
            paragraph_index      = p.get("paragraph_index", 0),
            content              = p["content"],
            content_type         = p.get("content_type"),
            content_quality      = p.get("content_quality"),
            speaker_notes        = p.get("speaker_notes"),
            slide_group_id       = p.get("slide_group_id"),
            slide_group_role     = p.get("slide_group_role"),
            ou_mentions          = ou_mentions_json,
            email_meta           = email_meta_json,
            email_chain_position = email_chain_pos,
            anchor_annotation    = anchor_ann_json,
        ))

    doc.passage_count = len(passages)
    doc.status        = "parsed"
    doc.parsed_at     = utcnow()
    doc.parse_error   = None
    from core import journal
    journal.record(db, doc.project_id, "parsed", document_id=doc.id, content_hash=doc.file_hash,
                   detail={"passages": len(passages)})
    db.commit()                       # passages visible, write lock released before the DOM classification LLM calls

    result["passages_created"] = len(passages)

    # Passages that need no AI work: automatic e-mails, quoted history whose original is in the corpus
    if _mail_meta:
        result["passages_set_aside"] = _mail.after_segmentation(db, doc, _automatic)

    # ── Step 1.4: DOM metadata classification (v0.32) ─────────────────────────
    if defer_metadata:
        result["metadata_deferred"] = True
    else:
        _classify_dom_metadata(db, doc=doc, passages=passages, api_key=api_key, result=result)

    return result


# ── Private helpers ───────────────────────────────────────────────────────────


def _apply_classification(doc, filepath: str, classification: dict) -> None:
    """Fill the document's empty fields from its classification (AI, or e-mail headers)."""
    if doc.document_type == "other" or not doc.document_type:
        doc.document_type = classification.get("document_type", "other")
    if not doc.title or doc.title == doc.filename:
        ai_title = classification.get("title", "")
        if ai_title:
            doc.title = ai_title
    if not doc.description:
        doc.description = classification.get("summary", "")
    if not doc.language and classification.get("language"):
        doc.language = classification["language"][:10]
    # An e-mail is dated by its sending date, not by a date read in its text
    if not doc.document_date and str(filepath or "").lower().endswith((".msg", ".eml")):
        try:
            from packages.documents.services.metadata_hints_service import file_properties as _fp
            doc.document_date = _fp(filepath).get("created") or None
        except Exception as _mail_exc:
            logger.debug("triage_document: e-mail date unreadable for %s: %s", filepath, _mail_exc)
    for field in ("document_date", "coverage_start", "coverage_end"):
        if not getattr(doc, field, None) and classification.get(field):
            setattr(doc, field, classification[field])


def apply_chunk_metadata(db_passages: list, metadata_results: list) -> int:
    """Write classify_chunk_metadata results onto their passages. Returns how many were classified."""
    import json as _json
    by_id = {p.id: p for p in db_passages}
    classified = 0
    for meta in metadata_results:
        passage_obj = by_id.get(meta.get("passage_id"))
        if passage_obj is None:
            continue
        existing = {}
        if passage_obj.chunk_metadata:
            try:
                existing = _json.loads(passage_obj.chunk_metadata)
            except Exception:
                existing = {}
        existing.update({k: v for k, v in meta.items() if k != "passage_id"})
        passage_obj.chunk_metadata     = _json.dumps(existing, ensure_ascii=False)
        passage_obj.metadata_skipped   = (meta.get("maturity_relevance", 0) == 0)
        passage_obj.metadata_confidence = meta.get("metadata_confidence")
        classified += 1
    return classified


def _classify_dom_metadata(db, *, doc, passages: list, api_key: str, result: dict) -> None:
    """
    Step 1.4 (v0.32) — classify DocumentPassages with DOM metadata at parse-time.
    Independent of AnalysisRun. Failure is non-fatal — wrapped in try/except.
    Updates result['metadata_classified'] in-place.
    """
    if not api_key or not passages:
        return
    try:
        from core.models import DocumentPassage as _DP
        from core.pipeline.signal_service import classify_chunk_metadata

        db_passages = (
            db.query(_DP)
            .filter(_DP.document_id == doc.id)
            .filter((_DP.metadata_skipped == False) | (_DP.metadata_skipped == None))  # noqa: E712 — set aside: no AI call
            .order_by(_DP.paragraph_index)
            .all()
        )
        if not db_passages:
            doc.metadata_ready = True
            return
        metadata_results = classify_chunk_metadata(
            db_passages,
            doc_type=doc.document_type or "",
            api_key=api_key,
        )
        classified = apply_chunk_metadata(db_passages, metadata_results)
        doc.metadata_ready = True
        db.flush()
        result["metadata_classified"] = classified
    except Exception as exc:
        logger.warning("Step 1.4 DOM metadata classification failed for doc %s: %s", doc.id, exc)
        doc.metadata_ready = False
        try:
            db.flush()
        except Exception as _flush_e:
            logger.debug("triage_document: flush failed (non-fatal): %s", _flush_e)
            try:
                db.rollback()
            except Exception as _exc:
                logging.getLogger(__name__).debug("ignored: %s", _exc)

def _clean_json(raw: str) -> str:
    raw = raw.strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```json?\s*", "", raw)
        raw = re.sub(r"\s*```$",      "", raw)
    return raw
