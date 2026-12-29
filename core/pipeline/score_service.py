"""
score_service — Phase 3b: Evidence extraction, score proposals, and full run orchestration.

Responsibilities:
    - extract_evidence_for_passage() : AI evidence linking per passage
    - generate_score_proposal()      : AI matrix cell scoring
    - execute_analysis_run()         : full run orchestration (was the bottom half of inference.py)
"""
from core.timeutil import utcnow

import json
from core.ai_json import safe_json_field
import logging

from sqlalchemy.orm import Session

from core.pipeline._utils import _clean_json
from core.pipeline._anthropic import llm_call
from core.errors import LLMBackendUnavailable
from core.pipeline.signal_service import (
    build_glossary_index,
    route_glossary,
    detect_node_signals,
    extract_node_assessment,
    signal_times,
)

logger = logging.getLogger("strada.inference")


# ── Prompts ───────────────────────────────────────────────────────────────────

EVIDENCE_PROMPT = """\
You are an evidence extraction engine for STRADA, an enterprise data management assessment tool.

Given a document passage, identify which of the following project entities (Business Targets,
Critical Capabilities, Business Processes) are mentioned or implied.

Project entities:
{entities_json}

Document passage (from "{doc_title}", page {page}):
---
{passage_text}
---

For each entity that is mentioned or strongly implied in this passage, return a JSON array of objects:
- "entity_type": "business_target" or "critical_capability" or "business_process"
- "entity_id": the ID from the list above
- "entity_name": the name for reference
- "confidence": 0.0 to 1.0
- "relevance_note": one sentence explaining the connection

If no entities are mentioned, return an empty array [].
Return ONLY valid JSON array, no markdown, no preamble."""


SCORING_PROMPT = """\
You are a scoring engine for STRADA, assessing impact relationships between business entities
based on documentary evidence.

Matrix type: {matrix_type_label}
Source entity: {source_name} (ID: {source_id})
Target entity: {target_name} (ID: {target_id})

Evidence passages linking these entities:
{evidence_text}

Based on this evidence, assess the impact level on a 0-4 scale:
- 0: No impact
- 1: Some impact — indirect or minor mentions
- 2: Significant impact — clear but not critical dependency
- 3: Highly impactful — strong dependency, multiple evidence points
- 4: Critical impact — fundamental dependency, extensively documented

Return a JSON object:
- "proposed_score": integer 0-4
- "confidence_level": "high", "medium", or "low"
- "reasoning": 2-3 sentences explaining the score
- "evidence_summary": one sentence summarizing the key evidence

Return ONLY valid JSON, no markdown, no preamble."""


MATRIX_TYPE_LABELS = {
    "bt_cc": "Business Targets → Critical Capabilities",
    "cc_bp": "Critical Capabilities → Business Processes",
    "bp_dc": "Business Processes → Data Capabilities",
    "dc_re": "Data Capabilities → Realizations",
}


# ── Public API ────────────────────────────────────────────────────────────────

def extract_evidence_for_passage(
    passage,           # DocumentPassage ORM instance
    doc,               # ProjectDocument ORM instance
    entities: dict,
    api_key: str,
) -> list:
    """
    Analyze a single passage to find evidence links to project entities.
    Returns list of EvidenceLink-ready dicts.
    """
    prompt = EVIDENCE_PROMPT.format(
        entities_json = json.dumps(entities, indent=2),
        doc_title     = doc.title or doc.filename,
        page          = passage.page_number or "?",
        passage_text  = passage.content[:2000],
    )

    try:
        data = llm_call(
            payload={
                "max_tokens": 1000,
                "messages": [{"role": "user", "content": prompt}],
            },
            api_key=api_key,
            timeout=30.0,
        )
        raw   = _clean_json(data.get("content", [{}])[0].get("text", ""))
        links = safe_json_field(raw, default=[], expect_type=list)
        return links if isinstance(links, list) else []

    except LLMBackendUnavailable:
        raise                         # an uncertain engine is not an empty answer
    except Exception as e:
        logger.warning("Evidence extraction failed for passage %s: %s", passage.id, e)
        return []


def generate_score_proposal(
    source_name: str,
    source_id: str,
    target_name: str,
    target_id: str,
    matrix_type: str,
    evidence_passages: list,
    api_key: str,
) -> dict:
    """
    Generate a single score proposal for a matrix cell.
    evidence_passages: list of {content, doc_title, page}
    """
    # Guard: skip passages with no content (DetachedInstanceError or missing data)
    valid_passages = [ep for ep in evidence_passages if ep.get("content")]
    if not valid_passages:
        logger.warning(
            "generate_score_proposal: no valid evidence passages for %s→%s — skipping API call",
            source_id, target_id,
        )
        return {"error": "No valid evidence passages"}

    evidence_text = "\n\n".join(
        f"[{ep.get('doc_title', '?')}, p.{ep.get('page', '?')}]: {ep['content'][:500]}"
        for ep in valid_passages
    )

    prompt = SCORING_PROMPT.format(
        matrix_type_label = MATRIX_TYPE_LABELS.get(matrix_type, matrix_type),
        source_name       = source_name,
        source_id         = source_id,
        target_name       = target_name,
        target_id         = target_id,
        evidence_text     = evidence_text[:4000],
    )

    try:
        data = llm_call(
            payload={
                "max_tokens": 500,
                "messages": [{"role": "user", "content": prompt}],
            },
            api_key=api_key,
            timeout=30.0,
        )
        raw = _clean_json(data.get("content", [{}])[0].get("text", ""))
        return safe_json_field(raw, default={}, expect_type=dict)

    except LLMBackendUnavailable:
        raise                         # an uncertain engine is not an empty answer
    except Exception as e:
        logger.warning("Score proposal generation failed: %s", e)
        return {"error": "Score proposal generation failed"}



# ── execute_analysis_run helpers (P6 decomposition) ──────────────────────────

def _setup_run_catalogs(db, *, project_id: int, doc_ids: list) -> dict:
    """
    Gather all DB data needed before the passage loop.

    Returns a dict with keys:
      passages, entities, existing_nodes_for_prompt,
      active_dc, available_dc, glossary_index
    """
    from core.models import (
        ProjectNode, DocumentPassage, ProjectDocument,
    )

    # Valid parsed documents
    docs_query = (
        db.query(ProjectDocument)
        .filter(ProjectDocument.project_id == project_id,
                ProjectDocument.status == "parsed")
    )
    if doc_ids:
        docs_query = docs_query.filter(ProjectDocument.id.in_(doc_ids))
    valid_docs = docs_query.all()
    valid_doc_ids = {d.id for d in valid_docs}

    from packages.documents.services.mail_triage_service import analysable, is_mail
    passages = analysable(
        db.query(DocumentPassage).filter(DocumentPassage.document_id.in_(valid_doc_ids)).all(),
        {d.id for d in valid_docs if is_mail(d)},
    )

    nodes = (
        db.query(ProjectNode)
        .filter(ProjectNode.project_id == project_id)
        .all()
    )
    entities: dict = {}
    for level in ("business_target", "critical_capability", "business_process"):
        entities[level] = [
            {"id": str(n.id), "name": n.name, "description": n.description or ""}
            for n in nodes if n.level == level
        ]

    level_map = {
        "business_target": "BT", "critical_capability": "CC",
        "business_process": "BP", "realization": "RE",
    }
    existing_nodes_for_prompt = [
        {"id": str(n.id), "level": level_map.get(n.level, n.level.upper()[:2]), "name": n.name}
        for n in nodes
    ]

    active_dc, available_dc = dc_catalogs(db, project_id)

    glossary_index = build_glossary_index(db, project_id=project_id)

    return {
        "passages": passages,
        "entities": entities,
        "existing_nodes_for_prompt": existing_nodes_for_prompt,
        "active_dc": active_dc,
        "available_dc": available_dc,
        "glossary_index": glossary_index,
    }


def _run_passage_loop(
    db, run, *,
    passages: list,
    entities: dict,
    existing_nodes_for_prompt: list,
    active_dc: list,
    available_dc: list,
    glossary_index,
    api_key: str,
    prog_db,
) -> dict:
    """
    Per-passage evidence extraction + signal detection.

    Returns {evidence_created, node_signals_raw, cancelled, passages_done}
    or sets run.status="cancelled" and returns early.
    """
    from core.models import EvidenceLink, AnalysisRun

    def _update_progress(done: int) -> bool:
        try:
            prog_run = prog_db.query(AnalysisRun).filter(AnalysisRun.id == run.id).first()
            if prog_run is None:
                return False
            prog_run.passages_done = done
            prog_db.commit()
            return bool(getattr(prog_run, "cancel_requested", False))
        except Exception:
            try:
                prog_db.rollback()
            except Exception as _e:
                logger.debug("prog_db rollback failed: %s", _e)
            return False

    evidence_created = 0
    node_signals_raw: list = []

    for i, passage in enumerate(passages):
        if _update_progress(i):
            run.status        = "cancelled"
            run.completed_at  = utcnow()
            run.error_message = "Cancelled by user"
            db.commit()
            return {"cancelled": True, "passages_done": i,
                    "evidence_created": 0, "node_signals_raw": []}

        doc = passage.document

        links = extract_evidence_for_passage(
            passage=passage, doc=doc, entities=entities, api_key=api_key,
        )
        for link_data in links:
            entity_type = link_data.get("entity_type", "")
            entity_id   = str(link_data.get("entity_id", ""))
            if entity_type not in ("business_target", "critical_capability", "business_process"):
                continue
            db.add(EvidenceLink(
                passage_id       = passage.id,
                entity_type      = entity_type,
                entity_id        = entity_id,
                source           = "ai_extracted",
                analysis_run_id  = run.id,
                confidence       = link_data.get("confidence", 0.5),
                relevance_note   = link_data.get("relevance_note", ""),
            ))
            evidence_created += 1
        db.commit()                   # release SQLite's write lock before the next LLM call

        doc_lang = getattr(doc, "language", None) or "en"
        glossary_collection = route_glossary(glossary_index, doc_lang)

        signals = detect_node_signals(
            passage=passage, doc=doc,
            existing_nodes=existing_nodes_for_prompt,
            active_dc=active_dc, available_dc=available_dc,
            glossary_collection=glossary_collection,
            api_key=api_key,
        )
        for s in signals:
            s["_passage_id"], s["_document_id"] = passage.id, passage.document_id
            s["_times"] = signal_times(s, doc)
        node_signals_raw.extend(signals)

    db.flush()
    return {
        "cancelled": False,
        "passages_done": len(passages),
        "evidence_created": evidence_created,
        "node_signals_raw": node_signals_raw,
    }


def _persist_run_signals(db, run, *, project_id: int, node_signals_raw: list) -> int:
    """
    Persist Signal ORM objects from raw signal dicts.

    Returns the count of signals created.
    """
    from core.models import Signal
    from core.pipeline.signal_service import component_and_lever, find_run_duplicate, merge_duplicate

    signals_created = 0
    for s in node_signals_raw:
        description = s.get("description") or s.get("proposed_desc") or ""
        if not description.strip():
            continue
        twin = find_run_duplicate(db, run.id, s)
        if twin is not None:
            merge_duplicate(twin, [s.get("_document_id")], s.get("signal_class"))
            continue
        db.add(Signal(
            analysis_run_id   = run.id,
            project_id        = project_id,
            source_passage_id = s.get("_passage_id"),
            raw_excerpt       = (s.get("raw_excerpt") or "")[:500],
            description       = description,
            signal_class      = s.get("signal_class"),
            temporality       = s.get("temporality", "uncertain"),
            ppsd_dimension    = component_and_lever(s.get("ppsd_dimension"))[0],
            lever             = component_and_lever(s.get("ppsd_dimension"))[1],
            motivation        = s.get("motivation", "constraint"),
            direction         = s.get("direction", "uncertain"),
            ai_confidence     = s.get("ai_confidence", "low"),
            temporal_status   = "active",
            frequency         = 1,
            source_document_ids = json.dumps([s["_document_id"]]) if s.get("_document_id") else None,
            dc_anchor_id      = s.get("dc_anchor_id") or (
                s.get("existing_node_id") if s.get("target_level") == "DC" else None
            ),
            dc_candidates         = json.dumps(s.get("dc_candidates") or []),
            glossary_terms_matched= json.dumps(s.get("glossary_terms_matched") or []),
            action_type       = s.get("action_type") if s.get("action_type") in ("create", "enrich") else None,
            target_level      = s.get("target_level") if s.get("target_level") in ("BT", "CC", "BP", "DC", "RE") else None,
            existing_node_id  = s.get("existing_node_id"),
            existing_node_type= s.get("existing_node_type"),
            proposed_name     = s.get("proposed_name"),
            proposed_desc     = s.get("proposed_desc"),
            parent_node_id    = s.get("parent_node_id"),
            status            = "proposed",
            # R-LLM-8: provenance stamped by detect_node_signals (was dropped on this path)
            llm_backend       = s.get("_llm_backend"),
            llm_model_id      = s.get("_llm_model_id"),
            llm_prompt_ver    = s.get("_llm_prompt_ver"),
            **extract_node_assessment(s),
            **(s.get("_times") or {}),
        ))
        signals_created += 1
    return signals_created


def execute_analysis_run(
    db: Session,
    run,               # AnalysisRun ORM instance
    api_key: str,
) -> dict:
    """
    Execute a full analysis run.

    Orchestrates three sub-steps via dedicated helpers:
      1. _setup_run_catalogs()  — DB queries
      2. _run_passage_loop()    — evidence extraction + signal detection
      3. _persist_run_signals() — write Signals to DB

    Returns:
        {status, evidence_created, proposals_created, signals_created, passages_analyzed}
    """
    from core.models import (
        DocumentPassage, EvidenceLink, ScoreProposal,
    )

    from packages.settings.services.model_pin_service import ModelPinMismatch, guard as _pin_guard
    try:
        _pin_guard(db, run.project_id)
    except ModelPinMismatch as exc:
        _fail(run, db, str(exc))
        return _failed_result(run.error_message)

    logger.info("execute_analysis_run started, run.id=%s", run.id)
    run.status     = "running"
    run.started_at = utcnow()
    db.commit()                       # visible at once; no write lock held during the run's LLM calls

    # ── Backend readiness (key check only for the Anthropic backend, via the LLM module) ──
    from core.pipeline._anthropic import check_backend_ready
    _not_ready = check_backend_ready(db, api_key)
    if _not_ready:
        _fail(run, db, _not_ready)
        return _failed_result(run.error_message)

    # ── Step 1: Gather catalogs ───────────────────────────────────────────────
    project_id = run.project_id
    doc_ids    = safe_json_field(run.document_ids, default=[], expect_type=list)

    catalogs = _setup_run_catalogs(db, project_id=project_id, doc_ids=doc_ids)
    passages = catalogs["passages"]

    if not passages:
        run.status        = "completed"
        run.completed_at  = utcnow()
        run.error_message = "No parsed passages found in corpus"
        db.flush()
        return {"status": "completed", "error": "No passages",
                "evidence_created": 0, "proposals_created": 0, "signals_created": 0}

    run.passages_total   = len(passages)
    run.passages_done    = 0
    run.cancel_requested = False
    db.commit()

    from packages.documents.services.run_context_service import record_analysis_manifest
    record_analysis_manifest(db, run, passages)       # V75-1: what this run reads, so it can be replayed

    from core.database import SessionLocal as _SL
    prog_db = _SL()

    # ── Step 2: Passage loop ──────────────────────────────────────────────────
    loop_result = _run_passage_loop(
        db, run,
        passages                = passages,
        entities                = catalogs["entities"],
        existing_nodes_for_prompt= catalogs["existing_nodes_for_prompt"],
        active_dc               = catalogs["active_dc"],
        available_dc            = catalogs["available_dc"],
        glossary_index          = catalogs["glossary_index"],
        api_key                 = api_key,
        prog_db                 = prog_db,
    )

    if loop_result["cancelled"]:
        try:
            prog_db.close()
        except Exception as _e:
            logger.debug("prog_db close (cancelled): %s", _e)
        return {
            "status": "cancelled",
            "evidence_created": 0, "proposals_created": 0,
            "signals_created": 0, "passages_analyzed": loop_result["passages_done"],
        }

    evidence_created  = loop_result["evidence_created"]
    node_signals_raw  = loop_result["node_signals_raw"]
    run.evidence_links_created = evidence_created

    # ── Step 3: Score proposals ───────────────────────────────────────────────
    proposals_created = 0
    matrix_configs = [
        ("bt_cc", "business_target",    "critical_capability"),
        ("cc_bp", "critical_capability", "business_process"),
    ]
    if run.matrix_type:
        matrix_configs = [(mt, s, t) for mt, s, t in matrix_configs if mt == run.matrix_type]

    entities = catalogs["entities"]
    for matrix_type, source_level, target_level in matrix_configs:
        source_nodes = entities.get(source_level, [])
        target_nodes = entities.get(target_level, [])
        if not source_nodes or not target_nodes:
            continue

        for s_node in source_nodes:
            s_evidence = (
                db.query(EvidenceLink)
                .filter(EvidenceLink.analysis_run_id == run.id,
                        EvidenceLink.entity_type == source_level,
                        EvidenceLink.entity_id   == s_node["id"])
                .all()
            )
            if not s_evidence:
                continue
            s_passage_ids = {e.passage_id for e in s_evidence}

            for t_node in target_nodes:
                t_evidence = (
                    db.query(EvidenceLink)
                    .filter(EvidenceLink.analysis_run_id == run.id,
                            EvidenceLink.entity_type == target_level,
                            EvidenceLink.entity_id   == t_node["id"])
                    .all()
                )
                shared = s_passage_ids & {e.passage_id for e in t_evidence}
                if not shared:
                    continue

                shared_passages = (
                    db.query(DocumentPassage)
                    .filter(DocumentPassage.id.in_(shared))
                    .all()
                )
                evidence_texts, evidence_link_ids = [], []
                for p in shared_passages:
                    evidence_texts.append({
                        "content":   p.content,
                        "doc_title": p.document.title or p.document.filename,
                        "page":      p.page_number,
                    })
                    for e in list(s_evidence) + list(t_evidence):
                        if e.passage_id == p.id:
                            evidence_link_ids.append(e.id)

                if db.new or db.dirty or db.deleted:
                    db.commit()       # never hold the SQLite write lock across an LLM call (16 Dec 2026 warning)
                scoring = generate_score_proposal(
                    source_name=s_node["name"], source_id=s_node["id"],
                    target_name=t_node["name"], target_id=t_node["id"],
                    matrix_type=matrix_type,
                    evidence_passages=evidence_texts,
                    api_key=api_key,
                )
                if scoring.get("error"):
                    continue

                db.add(ScoreProposal(
                    analysis_run_id  = run.id,
                    project_id       = project_id,
                    matrix_type      = matrix_type,
                    source_entity_id = s_node["id"],
                    target_entity_id = t_node["id"],
                    proposed_score   = scoring.get("proposed_score", 0),
                    confidence_level = scoring.get("confidence_level", "low"),
                    reasoning        = scoring.get("reasoning", ""),
                    evidence_link_ids= json.dumps(list(set(evidence_link_ids))),
                    evidence_count   = len(shared),
                    evidence_summary = scoring.get("evidence_summary", ""),
                    status           = "proposed",
                ))
                proposals_created += 1

    run.score_proposals_created = proposals_created

    # ── Step 4: Persist signals ───────────────────────────────────────────────
    signals_created       = _persist_run_signals(db, run, project_id=project_id,
                                                 node_signals_raw=node_signals_raw)
    run.signals_created   = signals_created
    run.status            = "completed"
    run.completed_at      = utcnow()
    run.passages_done     = len(passages)

    try:
        prog_db.close()
    except Exception as _e:
        logger.debug("prog_db close: %s", _e)

    return {
        "status":            "completed",
        "evidence_created":  evidence_created,
        "proposals_created": proposals_created,
        "signals_created":   signals_created,
        "passages_analyzed": len(passages),
    }



# ── Private helpers ───────────────────────────────────────────────────────────

def _fail(run, db, message: str):
    run.status        = "failed"
    run.completed_at  = utcnow()
    run.error_message = message
    db.flush()


def _failed_result(error_message: str) -> dict:
    return {
        "status":            "failed",
        "error":             error_message,
        "evidence_created":  0,
        "proposals_created": 0,
        "signals_created":   0,
    }


DC_LEVELS = ("l2_capability", "l3_sub_capability")     # DOMNode.level of the Data Capabilities (L2 / L3)


def dc_catalogs(db, project_id: int) -> tuple:
    """(active_dc, available_dc) of a project for the signal prompts.

    With a local Ollama model the entries carry id and label only: the 98 definitions would add ~9,000
    tokens to every prompt, more than a 4 GB GPU can hold. The cloud API gets the definitions.
    """
    from core.models import DOMNode, DOMActivation
    active_ids = {a.dom_node_id for a in db.query(DOMActivation)
                  .filter(DOMActivation.project_id == project_id, DOMActivation.active == True).all()}  # noqa: E712
    nodes = db.query(DOMNode).filter(DOMNode.level.in_(DC_LEVELS)).all()
    try:
        from core.pipeline._anthropic import _get_backend_config
        compact = _get_backend_config(db).get("backend") == "ollama"
    except Exception:
        compact = False

    def entry(dn):
        e = {"id": dn.id, "label": dn.label_en or dn.id}
        if not compact:
            e["desc"] = dn.definition_en or ""
        return e
    return ([entry(dn) for dn in nodes if dn.id in active_ids],
            [entry(dn) for dn in nodes if dn.id not in active_ids])
