from core.timeutil import utcnow
from core.ai_json import safe_json_field
import logging

logger = logging.getLogger("strada.corpus")


class _CancelledError(Exception):
    """Sentinel raised inside passage loop when cancel_requested is detected."""

"""
Corpus service — sequential multi-document analysis run.

A corpus run processes documents one by one in corpus_order, injecting
the cumulative signal context from previous documents into each subsequent
AI call. This enables cross-document reasoning:

  Doc 1 (IT Strategy) → 8 signals
  Doc 2 (EY Maturity) → knows signals from Doc 1, produces 5 new + 3 confirming
  Doc 3 (NGCC Roadmap) → knows signals from Doc 1+2, produces 4 new + 6 confirming

After each document, auto-merge runs on signals sharing the same
(dc_anchor_id, direction, signal_class) — obvious duplicates get merged
automatically. The analyst reviews the canonical signal list.

Architecture:
  create_corpus_run()   — allocate AnalysisRun + set corpus_order on docs
  execute_corpus_run()  — sequential execution with context injection
  _run_single_doc()     — delegate to core.inference for one document
  _auto_merge_pass()    — merge obvious signal duplicates after each doc
  get_corpus_status()   — progress + per-document signal counts
"""

import json

from core.pipeline.signal_service import component_and_lever, extract_node_assessment, signal_times, stronger_class
from typing import Optional

from sqlalchemy.orm import Session

from core.models import (
    AnalysisRun, ProjectDocument, DocumentPassage, Signal,
)
from packages.documents.services import analysis_service, signal_service


# ── R-LLM-5: AI confidence cap ────────────────────────────────────────────────
# A signal declared "high" confidence by the LLM requires sufficient textual
# evidence in the raw excerpt. If the excerpt is too short to support a high
# confidence claim, cap it to "medium". This mirrors the TIF confidence cap
# applied to metadata_confidence and avoids the LLM over-asserting on
# sparse passages.
#
# Threshold: 80 chars in the raw_excerpt (after stripping whitespace).
# Rationale: a credible organisational assertion needs at least a sentence of
# supporting evidence. Sub-sentence excerpts (< 80 chars) are almost always
# fragments where "high" is aspirational, not evidenced.
#
# This cap is applied at Signal creation time only (new runs). Existing signals
# already in the DB are not retroactively modified.

_MIN_EVIDENCE_CHARS_FOR_HIGH = 80  # configurable via dom_dl.signal_scoring.min_evidence_chars


def _get_passage_annotation_injection(db, project_id: int, doc_id: int, passage_id: int):
    """
    Build a merged AnnotationInjection for a passage:
    - Document-level annotations (apply to ALL passages of the document)
    - Passage-level annotations (apply ONLY to this passage)

    The two corpora are merged and sorted (critical first, then weight desc).
    Returns None silently on any error — never blocks the corpus run.
    """
    try:
        from core.pipeline.annotation_prompt_injector import (
            get_annotation_injection,
            AnnotationInjection,
        )
        # Document-level annotations — context for all passages
        doc_inj = get_annotation_injection(
            project_id  = project_id,
            object_type = "document",
            object_id   = str(doc_id),
            db          = db,
            max_tokens  = 400,
        )
        # Passage-level annotations — precise context for this passage only
        pas_inj = get_annotation_injection(
            project_id  = project_id,
            object_type = "passage",
            object_id   = str(passage_id),
            db          = db,
            max_tokens  = 400,
        )

        if doc_inj.is_empty and pas_inj.is_empty:
            return AnnotationInjection()

        # Merge: passage annotations first (more specific), then document
        merged_chunks = pas_inj.eligible + doc_inj.eligible
        merged_chunks.sort(key=lambda c: (c.marker != "critical", -c.weight))

        # Build merged section
        from core.pipeline.annotation_prompt_injector import _format_chunk
        from core.models import WorkAnnotation

        # Fetch created_at for age display
        ann_ids = list({c.annotation_id for c in merged_chunks})
        ann_dates = {}
        try:
            rows = db.query(WorkAnnotation.id, WorkAnnotation.created_at).filter(
                WorkAnnotation.id.in_(ann_ids)
            ).all()
            ann_dates = {r.id: r.created_at for r in rows}
        except Exception:  # noqa: silent — intentional fallback
            ann_dates = {}
        lines = []
        used = 0
        cap = 800 * 4  # 800 tokens approx
        for chunk in merged_chunks:
            line = _format_chunk(chunk, ann_dates.get(chunk.annotation_id))
            if used + len(line) > cap:
                break
            lines.append(line)
            used += len(line)

        if not lines:
            # Only expiry notices
            notices = []
            if doc_inj.has_expired:
                notices.append("[NOTE: Document annotations have expired — reduced confidence]")
            if pas_inj.has_expired:
                notices.append("[NOTE: Passage annotations have expired — reduced confidence]")
            section = "\n".join(notices) + "\n" if notices else ""
            return AnnotationInjection(section=section, has_expired=bool(notices))

        section = "\n## Expert Annotations (human-verified knowledge)\n" + "\n".join(lines) + "\n"
        return AnnotationInjection(
            section      = section,
            chunk_count  = len(lines),
            has_expired  = doc_inj.has_expired or pas_inj.has_expired,
            total_ann    = doc_inj.total_ann + pas_inj.total_ann,
        )
    except Exception as exc:
        logger.debug("_get_passage_annotation_injection failed — %s", exc)
        return None


def _cap_ai_confidence(ai_confidence: str, raw_excerpt: str) -> str:
    """
    Cap ai_confidence to 'medium' if the raw excerpt is too short to justify
    a 'high' confidence claim.

    Rules:
      - Only affects ai_confidence == "high".
      - Caps to "medium" when len(raw_excerpt.strip()) < _MIN_EVIDENCE_CHARS_FOR_HIGH.
      - "medium" and "low" are left unchanged.
      - Empty or None excerpt → caps "high" to "medium" as well.

    This function is pure (no DB, no side-effects) — easy to unit test.
    """
    if ai_confidence != "high":
        return ai_confidence
    evidence = (raw_excerpt or "").strip()
    if len(evidence) < _MIN_EVIDENCE_CHARS_FOR_HIGH:
        return "medium"
    return "high"


# ══════════════════════════════════════════════════════════════
# CREATE
# ══════════════════════════════════════════════════════════════

def create_corpus_run(
    db: Session,
    *,
    project_id: int,
    launched_by: int,
    document_ids: list,
    label: str = "",
    description: str = "",
    doc_type_filter: list = None,
    collection_run_id: int = None,
    analysis_mode: str = None,
) -> dict:
    """
    Create a corpus analysis run over an ordered set of documents.

    - Sets corpus_order (1-based) on each ProjectDocument
    - Creates an AnalysisRun with run_mode = "corpus"
    - Returns { run_id, document_count, ordered_docs }
    """
    if not document_ids:
        return {"error": "document_ids must not be empty"}

    # Validate docs belong to project
    docs = (
        db.query(ProjectDocument)
        .filter(
            ProjectDocument.id.in_(document_ids),
            ProjectDocument.project_id == project_id,
        )
        .all()
    )
    if len(docs) != len(document_ids):
        found = {d.id for d in docs}
        missing = [did for did in document_ids if did not in found]
        return {"error": f"Documents not found or wrong project: {missing}"}

    doc_map = {d.id: d for d in docs}

    # V75-9: a batch run (period close…) does not read again what a flux run already read: its signals are in the
    # flux runs, arbitrated or waiting, and reading them again would count every fact twice.
    flux_read = set() if (label or "").startswith("Flux — ") else _read_by_flux_runs(db, project_id)
    skipped_flux = [d for d in document_ids if d in flux_read]
    if skipped_flux:
        document_ids = [d for d in document_ids if d not in flux_read]
        if not document_ids:
            return {"error": "Every selected document was already read by a flux run: its signals are in the "
                             "flux runs' reviews."}
        description = ((description or "") + f"\n{len(skipped_flux)} document(s) already read by a flux run "
                       "were left out (their signals are in the flux runs).").strip()

    # Assign corpus_order according to the supplied sequence
    for position, doc_id in enumerate(document_ids, start=1):
        doc_map[doc_id].corpus_order = position

    # Create the run
    run = analysis_service.create_run(
        db,
        project_id=project_id,
        launched_by=launched_by,
        label=label or f"Corpus Run ({len(document_ids)} docs)",
        description=description,
    )

    # Override document_ids with the ordered list
    run.document_ids = json.dumps(document_ids)
    run.document_count = len(document_ids)
    if doc_type_filter:
        run.doc_type_filter = json.dumps(doc_type_filter)
    if collection_run_id:
        run.collection_run_id = collection_run_id

    # UX-CORPUS-01: pre-select analysis_mode from CollectionRun.run_type if not supplied
    if analysis_mode is not None:
        run.analysis_mode = analysis_mode
    elif collection_run_id:
        from core.models import CollectionRun as _CR
        _cr = db.query(_CR).filter(_CR.id == collection_run_id).first()
        if _cr:
            run.analysis_mode = (
                "baselining" if _cr.run_type == "baseline" else "signal_detection"
            )

    db.flush()

    ordered_docs = [
        {
            "position": pos,
            "doc_id": doc_id,
            "filename": doc_map[doc_id].filename,
            "title": doc_map[doc_id].title or doc_map[doc_id].filename,
            "document_maturity": doc_map[doc_id].document_maturity,
            "status": doc_map[doc_id].status,
        }
        for pos, doc_id in enumerate(document_ids, start=1)
    ]

    return {
        "run_id": run.id,
        "run_number": run.run_number,
        "skipped_flux": len(skipped_flux),
        "document_count": len(document_ids),
        "ordered_docs": ordered_docs,
    }


# ══════════════════════════════════════════════════════════════
# EXECUTE
# ══════════════════════════════════════════════════════════════

def target_dc_of(run) -> str | None:
    """The one DC a PPSD scan targets (``analysis_runs.target_entities``), or None."""
    ids = safe_json_field(getattr(run, "target_entities", None), default=[], expect_type=list)
    return str(ids[0]) if len(ids) == 1 and ids[0] else None


def execute_corpus_run(
    db: Session,
    *,
    run_id: int,
    project_id: int,
    api_key: str,
    auto_merge: bool = True,
    confidence_threshold: float = 0.8,
    target_dc_anchor: str = None,
    task_id: int | None = None,
    skip_doc_ids: set | None = None,
    context=None,
) -> dict:
    """
    Execute a corpus run sequentially.

    V75-1: the run follows its manifest (written at the first start) and gets its context from ``context`` — a
    run_context_service source; by default a LiveContext that records the snapshot.

    For each document in corpus_order:
      1. Build a "prior signals" context from signals already validated/proposed
         in this run (from all previous documents)
      2. Inject that context into the AI prompt via execute_analysis_run_for_doc()
      3. After each doc, run an auto-merge pass on obvious duplicates

    Returns:
      { status, docs_processed, total_signals, auto_merged, tensions_found }
    """
    run = analysis_service.get_run(db, run_id=run_id, project_id=project_id)
    if not run:
        return {"error": "Run not found"}

    if run.status not in ("pending", "failed"):
        return {"error": f"Run is already {run.status}"}
    target_dc_anchor = target_dc_anchor or target_dc_of(run)      # a PPSD scan stays one when re-run or replayed

    from packages.settings.services.model_pin_service import ModelPinMismatch, guard as _pin_guard
    try:
        if not getattr(run, "is_shadow", False):      # a replay compares models: the project's pin is not for it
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

    doc_ids = safe_json_field(run.document_ids, default=[], expect_type=list)
    if not doc_ids:
        return {"error": "No documents in corpus"}

    # PERF-01: pre-load all corpus documents in one query to avoid N+1
    _docs_by_id: dict = {
        d.id: d
        for d in db.query(ProjectDocument)
        .filter(ProjectDocument.id.in_(doc_ids))
        .all()
    }

    # Resolve type filter from run (if set)
    _type_filter = None
    if run.doc_type_filter:
        filter_list = safe_json_field(run.doc_type_filter, default=[], expect_type=list)
        if filter_list:
            _type_filter = set(filter_list)

    # V75-1 step 2: the manifest fixes what is read and in which order (written once, at the first start); the
    # context source builds the context (and records the snapshot) or reads it back for a replay.
    from packages.documents.services import run_context_service as rcs
    manifest = rcs.get_manifest(db, run.id)
    if manifest is None:
        manifest = rcs.build_manifest(db, run, _docs_by_id, doc_ids, type_filter=_type_filter)
    ctx = context or rcs.LiveContext(db, run)

    run.status = "running"
    run.started_at = run.started_at or utcnow()
    run.passages_total = len(rcs.manifest_passages(manifest))
    db.flush()
    db.commit()

    shadow = bool(getattr(run, "is_shadow", False))
    from core.pipeline import _anthropic as _llm
    meter = safe_json_field(manifest.usage, default={}, expect_type=dict)
    _meter_token = _llm.RUN_METER.set(meter)
    _greedy_token = _llm.REPLAY_GREEDY.set(shadow)
    if shadow:
        db.info["include_shadow"] = True          # the replay reads its own shadow signals (prior context, merge)
    try:
        return _corpus_loop(db, run=run, run_id=run_id, project_id=project_id, api_key=api_key, manifest=manifest,
                            ctx=ctx, rcs=rcs, docs_by_id=_docs_by_id, doc_ids=doc_ids, auto_merge=auto_merge,
                            confidence_threshold=confidence_threshold, target_dc_anchor=target_dc_anchor,
                            skip_doc_ids=skip_doc_ids, shadow=shadow, meter=meter)
    finally:
        _llm.RUN_METER.reset(_meter_token)
        _llm.REPLAY_GREEDY.reset(_greedy_token)
        if shadow:
            db.info.pop("include_shadow", None)
        ctx.close()


def _left_out_of_plan(plan: list, doc_ids: list, docs_by_id: dict) -> list:
    """Result rows of the run's documents the manifest does not read (missing, not parsed, filtered, empty)."""
    planned = {d for d, _ in plan}
    out = []
    for d in doc_ids:
        if d in planned:
            continue
        doc = docs_by_id.get(d)
        reason = "not found" if doc is None else ("not parsed" if doc.status != "parsed" else "excluded by filter or empty")
        out.append({"doc_id": d, "skipped": True, "reason": reason})
    return out


def _cancelled(db, run, manifest, ctx, meter, position: int) -> bool:
    """True (and the run marked cancelled, its usage and snapshot kept) when a cancel was asked."""
    db.refresh(run)
    if not (run.status == "cancelled" or getattr(run, "cancel_requested", False)):
        return False
    logger.info("Corpus run %d cancelled — stopping after %d documents.", run.id, position - 1)
    run.status = "cancelled"
    run.completed_at = utcnow()
    manifest.usage = json.dumps(meter)
    ctx.checkpoint(db)
    db.commit()
    return True


def _corpus_loop(db, *, run, run_id, project_id, api_key, manifest, ctx, rcs, docs_by_id, doc_ids, auto_merge,
                 confidence_threshold, target_dc_anchor, skip_doc_ids, shadow, meter) -> dict:
    """The document loop of execute_corpus_run, driven by the manifest (V75-1)."""
    total_signals = 0
    auto_merged_total = 0
    per_doc_results = []

    # Build per-run indexes once — shared across all documents and passages
    _ou_index, _tensions_index, _skos_intermap_index, _glossary_index, _dc_index = ctx.indexes()

    # ANA-03: build rejected signals context once per corpus run (negative examples)
    _rejected_signals = ctx.rejected_signals()
    if _rejected_signals:
        logger.debug("corpus run %d: %d rejected signals loaded as negative examples",
                     run_id, len(_rejected_signals))
    _base = ctx.catalogs()
    if ctx.kind == "live" and not manifest.context_hashes:
        manifest.context_hashes = json.dumps(rcs.context_hashes(ctx.data))
    ctx.checkpoint(db)
    db.commit()

    plan = rcs.doc_plan(manifest)
    per_doc_results.extend(_left_out_of_plan(plan, doc_ids, docs_by_id))
    done = manifest.processed or 0
    seen = 0
    for position, (doc_id, pids) in enumerate(plan, start=1):
        seen += len(pids)
        # Skip docs already processed before a restart (resume: the manifest says how far the run got)
        if seen <= done or (skip_doc_ids and doc_id in skip_doc_ids):
            per_doc_results.append({"position": position, "doc_id": doc_id,
                                    "skipped": True, "reason": "already processed"})
            continue

        # Cancellation: check CollectionRun status / cancel_requested flag
        if _cancelled(db, run, manifest, ctx, meter, position):
            return {
                "status": "cancelled",
                "docs_processed": len([r for r in per_doc_results if not r.get("skipped")]),
                "total_signals": total_signals,
                "cancelled_at_position": position,
            }

        doc = docs_by_id.get(doc_id)  # PERF-01: dict lookup, no query
        if not doc or doc.status != "parsed":
            per_doc_results.append({
                "position": position,
                "doc_id": doc_id,
                "skipped": True,
                "reason": "not parsed" if doc else "not found",
            })
            continue

        # Build prior context from signals already produced in this run
        prior_signals = _get_prior_signals_context(db, run_id=run_id, project_id=project_id)

        # R-CAL-6: incremental tensions index rebuild every 5 documents so that
        # tensions emerging mid-run are visible to subsequent passages.
        # (position is 1-based, so rebuild at doc 5, 10, 15, …) — a replay re-injects the recorded index.
        if position > 1 and position % 5 == 0:
            try:
                _tensions_index = ctx.tensions_at(position)
                logger.debug(
                    "corpus run %d: tensions index rebuilt at doc %d — %d DCs",
                    run_id, position, len(_tensions_index),
                )
            except Exception as _ti_rebuild_err:
                logger.debug("incremental tension rebuild skipped: %s", _ti_rebuild_err)

        # Execute inference for this document
        try:
            doc_result = _run_single_doc(
                db,
                run=run,
                doc=doc,
                api_key=api_key,
                prior_signals_context=prior_signals,
                rejected_signals=_rejected_signals,
                target_dc_anchor=target_dc_anchor,
                ou_index=_ou_index,
                tensions_index=_tensions_index,
                glossary_index=_glossary_index,
                dc_index=_dc_index,
                skos_intermap_index=_skos_intermap_index,
                context=ctx,
                passage_ids=pids,
                base=_base,
            )
        except _CancelledError:
            run.status = "cancelled"
            run.completed_at = utcnow()
            db.commit()
            return {
                "status": "cancelled",
                "docs_processed": len([r for r in per_doc_results if not r.get("skipped")]),
                "total_signals": total_signals,
            }

        signals_this_doc = doc_result.get("signals_created", 0)
        total_signals += signals_this_doc

        # Auto-merge pass after each document
        auto_merged = 0
        if auto_merge and signals_this_doc > 0:
            auto_merged = _auto_merge_pass(
                db,
                run_id=run_id,
                project_id=project_id,
                confidence_threshold=confidence_threshold,
            )
            auto_merged_total += auto_merged

        per_doc_results.append({
            "position": position,
            "doc_id": doc_id,
            "filename": doc.filename,
            "signals_created": signals_this_doc,
            "auto_merged": auto_merged,
            "error": doc_result.get("error"),
        })

        rcs.mark_processed(db, manifest, len(pids))
        manifest.usage = json.dumps(meter)
        if position % rcs.SAVE_EVERY_DOCS == 0:
            ctx.checkpoint(db)
        db.commit()

    manifest.usage = json.dumps(meter)
    ctx.checkpoint(db, final=True)
    db.commit()
    if shadow:              # a replay is compared, not analysed: no tensions, reversals or anchor check
        run.status, run.completed_at = "completed", utcnow()
        run.signals_created = total_signals
        db.commit()
        tensions_found, inter_period_reversals = 0, 0
    else:
        tensions_found, inter_period_reversals = _corpus_run_post_processing(
            db, run=run, run_id=run_id, project_id=project_id,
            total_signals=total_signals,
        )

    return {
        "status": "completed",
        "docs_processed": len([r for r in per_doc_results if not r.get("skipped")]),
        "docs_skipped":   len([r for r in per_doc_results if r.get("skipped")]),
        "total_signals":  total_signals,
        "auto_merged":    auto_merged_total,
        "tensions_found": tensions_found,
        "inter_period_reversals": inter_period_reversals,
        "per_doc": per_doc_results,
    }


# ══════════════════════════════════════════════════════════════
# INTERNAL — single document execution
# ══════════════════════════════════════════════════════════════



def _corpus_run_post_processing(
    db, *, run, run_id: int, project_id: int, total_signals: int
) -> tuple:
    """
    Post-loop processing for execute_corpus_run.

    Detects tensions (intra-run) and inter-period reversals (ANA-08),
    then marks the run as completed.

    Returns (tensions_found: int, inter_period_reversals: int).
    """
    from packages.documents.services import signal_service

    tensions_found = 0
    try:
        tensions = signal_service.detect_tensions(db, project_id=project_id)
        tensions_found = len(tensions)
    except Exception as e:
        logger.warning("corpus run %d: tension detection failed: %s", run_id, e)

    inter_period_reversals = 0
    try:
        from packages.documents.services.tension_service import detect_inter_period_reversals
        reversals = detect_inter_period_reversals(db, project_id=project_id, newer_run_id=run_id)
        inter_period_reversals = len(reversals)
        if reversals:
            db.commit()
            logger.info("ANA-08: %d inter-period reversal(s) for run #%d", inter_period_reversals, run_id)
    except Exception as e:
        logger.warning("ANA-08 inter-period reversal detection failed: %s", e)

    # V75-4: anchor check of the run's proposed signals (commits; never fails the run)
    db.commit()
    from packages.documents.services.anchor_check_service import check_run_safely
    check_run_safely(db, project_id, run_id)

    run.status        = "completed"
    run.completed_at  = utcnow()
    run.signals_created = total_signals
    db.flush()
    db.commit()
    from packages.documents.services.run_handover_service import hand_over_safely
    hand_over_safely(db, project_id, run_id)

    return tensions_found, inter_period_reversals


def _build_corpus_indexes(db, *, run_id: int, project_id: int) -> tuple:
    """
    Build all per-run indexes once, shared across all documents and passages.

    Returns (ou_index, tensions_index, skos_intermap_index, glossary_index, dc_index).
    Each index gracefully defaults to None / {} on import or build failure.
    """
    # OUIndex — OU/DC mapping for passage enrichment
    ou_index = None
    try:
        from core.pipeline.passage_enrichment_service import build_ou_index as _build_ou
        ou_index = _build_ou(db, project_id)
        logger.debug("corpus run %d: OUIndex built — %d OUs, %d DC mappings",
                     run_id, len(ou_index.ou_by_name), len(ou_index.dom_dc_by_mapping))
    except Exception as e:
        logger.debug("build_ou_index skipped: %s", e)

    # Tensions index — AI-04
    tensions_index: dict = {}
    try:
        from packages.documents.services.tension_service import build_tensions_index as _build_ti
        tensions_index = _build_ti(db, project_id=project_id)
        logger.debug("corpus run %d: tensions index built — %d DCs", run_id, len(tensions_index))
    except Exception as e:
        logger.debug("build_tensions_index skipped: %s", e)

    # SKOS intermap index — R-SEM-3
    skos_intermap_index: dict = {}
    try:
        from core.pipeline.signal_service import build_skos_intermap_index as _build_skos
        skos_intermap_index = _build_skos(db, project_id=project_id)
        logger.debug("corpus run %d: SKOS intermap built — %d DCs", run_id, len(skos_intermap_index))
    except Exception as e:
        logger.debug("build_skos_intermap_index skipped: %s", e)

    # RAG vector indexes — AI-03
    glossary_index = None
    dc_index       = None
    try:
        from packages.documents.services.vector_index_service import (
            build_glossary_index as _build_gi,
            build_dc_index       as _build_dci,
        )
        glossary_index = _build_gi(db, project_id=project_id)
        dc_index       = _build_dci(db, project_id=project_id)
        logger.debug(
            "corpus run %d: RAG indexes built — %d glossary terms, %d DCs (backend: %s)",
            run_id, glossary_index.item_count, dc_index.item_count, glossary_index.backend_name,
        )
    except Exception as e:
        logger.debug("RAG index build skipped: %s", e)

    return ou_index, tensions_index, skos_intermap_index, glossary_index, dc_index


def base_catalogs(db, project_id: int) -> dict:
    """The part of the per-document catalogues that does not depend on the run's own signals: the two DC catalogues,
    the project's nodes and the glossary collection. Built once at run start (V75-1: recorded in the snapshot)."""
    from core.models import ProjectNode
    from core.inference import build_glossary_collection
    from core.pipeline.score_service import dc_catalogs
    active_dc, available_dc = dc_catalogs(db, project_id)
    level_map = {
        "business_target": "BT", "critical_capability": "CC",
        "business_process": "BP", "realization": "RE",
    }
    nodes = [
        {"id": str(n.id), "level": level_map.get(n.level, n.level.upper()[:2]), "name": n.name}
        for n in db.query(ProjectNode).filter(ProjectNode.project_id == project_id).all()
    ]
    return {"active_dc": active_dc, "available_dc": available_dc, "nodes": nodes,
            "glossary_collection": build_glossary_collection(db, project_id=project_id, lang="en")}


def _build_doc_catalogs(db, *, run, prior_signals_context: list, target_dc_anchor: str = None,
                        base: dict = None) -> dict:
    """
    Build DC catalog, node list, and document context header for _run_single_doc.

    When target_dc_anchor is provided, active_dc is narrowed to that single DC
    so the AI focuses exclusively on its PPSD dimensions. ``base`` is the run's base catalogues (context source);
    without it they are read from the database.

    Returns: {active_dc, available_dc, existing_nodes, doc_context_header,
              glossary_collection, target_dc_anchor}
    """
    base = base or base_catalogs(db, run.project_id)
    active_dc, available_dc = list(base.get("active_dc") or []), list(base.get("available_dc") or [])
    existing_nodes = [dict(n) for n in base.get("nodes") or []]
    for s in prior_signals_context:
        existing_nodes.append({
            "id": str(s["id"]),
            "level": s.get("target_level") or "DC",
            "name": s.get("proposed_name") or s.get("description", "")[:80],
            "_is_corpus_signal": True,
        })

    # Sort: corpus signals (most useful for dedup) first, then DC nodes, then others.
    # The cap of 40 in signal_service.py ensures the prompt stays within budget.
    _priority = {"_is_corpus_signal": 0, "DC": 1, "BP": 2, "CC": 3, "BT": 4, "RE": 5}
    existing_nodes.sort(
        key=lambda n: (_priority.get(
            "DC" if not n.get("_is_corpus_signal") else "_is_corpus_signal",
            9
        ), 0)
    )

    glossary_collection = base.get("glossary_collection")

    # ── DC narrowing: when scanning for a specific DC anchor ──────────────────
    # Move all other DCs to available so the AI focuses only on the target.
    if target_dc_anchor:
        focus = [dc for dc in active_dc if dc["id"] == target_dc_anchor]
        rest  = [dc for dc in active_dc if dc["id"] != target_dc_anchor]
        active_dc   = focus if focus else active_dc   # fallback: keep all if not found
        available_dc = rest + available_dc

    return {
        "active_dc":           active_dc,
        "available_dc":        available_dc,
        "existing_nodes":      existing_nodes,
        "glossary_collection": glossary_collection,
        "target_dc_anchor":    target_dc_anchor,
    }


def _build_doc_context_header(doc) -> str:
    """Build the document context header injected into AI signal detection prompt."""
    from datetime import date as _date
    from calendar import monthrange

    def _parse_start(s):
        if not s: return None
        try:
            s = str(s).strip()
            if len(s) == 7 and "-Q" in s:
                y, q = int(s[:4]), int(s[6])
                return _date(y, {1:1,2:4,3:7,4:10}[q], 1)
            if len(s) == 7 and s[4] == "-":
                return _date(int(s[:4]), int(s[5:7]), 1)
            if len(s) == 4:
                return _date(int(s), 1, 1)
        except Exception as _e:
            logger.debug("corpus date parse failed for %r: %s", s, _e)
        return None

    def _parse_end(s):
        if not s: return None
        try:
            s = str(s).strip()
            if len(s) == 7 and "-Q" in s:
                y, q = int(s[:4]), int(s[6])
                em = {1:3,2:6,3:9,4:12}[q]
                return _date(y, em, monthrange(y, em)[1])
            if len(s) == 7 and s[4] == "-":
                y, m = int(s[:4]), int(s[5:7])
                return _date(y, m, monthrange(y, m)[1])
            if len(s) == 4:
                return _date(int(s), 12, 31)
        except Exception as _exc:  # noqa: silent — intentional fallback
            logging.getLogger(__name__).debug("ignored: %s", _exc)
        return None

    today = _date.today()
    cs = _parse_start(getattr(doc, "coverage_start", None))
    ce = _parse_end(getattr(doc, "coverage_end", None))
    if cs and ce:
        doc_status = "Planned" if today < cs else ("Past" if today > ce else "In-Force")
    else:
        doc_status = "Unknown"

    period_line = ""
    if getattr(doc, "document_date", None):
        period_line += f"Produced: {doc.document_date}  "
    if getattr(doc, "coverage_start", None):
        period_line += f"Covers: {doc.coverage_start} → {getattr(doc, 'coverage_end', None) or '?'}"

    doc_type_label = (doc.document_type or "").replace("_", " ").title()

    # ANA-01: Derive a temporality calibration hint from document date vs today
    # This guides the LLM to assign temporality consistently with the document timeline.
    from datetime import date as _today_mod
    _today = _today_mod.today()
    _doc_date = _parse_start(getattr(doc, "document_date", None))
    _cov_start = cs
    _cov_end   = ce

    # Build temporality hint: 3 tiers based on document age and coverage
    if _doc_date and _doc_date > _today:
        # Future-dated document (strategy plan, roadmap)
        _temp_hint = (
            "TEMPORALITY CALIBRATION: This document is dated in the future "
            f"({doc.document_date}). Signals about things not yet in place → 'planned'. "
            "Signals describing ongoing situations already in effect → 'present'. "
            "Signals about past decisions that led to this plan → 'past'."
        )
    elif _cov_end and _cov_end < _today and (_today - _cov_end).days > 548:
        # Coverage ended more than 18 months ago → predominantly historical
        _temp_hint = (
            "TEMPORALITY CALIBRATION: This document covers a period that ended more than "
            f"18 months ago (coverage: {doc.coverage_start} → {doc.coverage_end}). "
            "Default temporality → 'past' UNLESS the signal describes a situation "
            "explicitly confirmed as still ongoing today."
        )
    elif _cov_start and _cov_start > _today:
        # Coverage starts in future
        _temp_hint = (
            "TEMPORALITY CALIBRATION: This document covers a future period starting "
            f"{doc.coverage_start}. Signals about future commitments → 'planned'. "
            "Signals about current preparatory actions → 'present'."
        )
    elif _doc_date and (_today - _doc_date).days > 365:
        # Document produced more than 1 year ago, no explicit coverage end
        _temp_hint = (
            f"TEMPORALITY CALIBRATION: This document was produced {doc.document_date} "
            f"({(_today - _doc_date).days // 30} months ago). "
            "Favour 'past' for situations described as accomplished or in progress at that time. "
            "Use 'present' only if the signal describes a structural situation "
            "plausibly still in force today."
        )
    else:
        _temp_hint = (
            "TEMPORALITY CALIBRATION: Use linguistic cues in the passage to assign temporality "
            "(past tense → 'past', present/ongoing → 'present', future/planned → 'planned', "
            "ambiguous → 'uncertain'). Do NOT override with document date alone."
        )

    return (
        f"Document type: {doc_type_label}\n"
        f"Document title: {doc.title or doc.filename}\n"
        + (f"Period: {period_line.strip()}\n" if period_line else "")
        + f"Analytical status: {doc_status}\n"
        + f"{_temp_hint}\n"
        + f"Description: {(doc.description or '').strip()}"
    ).strip()



def _run_single_doc(
    db: Session,
    *,
    run: AnalysisRun,
    doc: ProjectDocument,
    api_key: str,
    prior_signals_context: list,
    rejected_signals: list = None,   # ANA-03: negative examples
    target_dc_anchor: str = None,
    ou_index=None,
    tensions_index=None,
    glossary_index=None,
    dc_index=None,
    skos_intermap_index: dict = None,  # R-SEM-3: enterprise vocabulary bridge
    context=None,                      # V75-1: the run's context source (run_context_service)
    passage_ids: list = None,          # V75-1: the passages of this document, in manifest order
    base: dict = None,                 # V75-1: base catalogues of the run
) -> dict:
    """
    Run signal detection for a single document within a corpus run.

    When target_dc_anchor is set, the AI focuses exclusively on PPSD signals
    for that specific DC anchor.

    ou_index (v0.44-revised): pre-built OUIndex passed from execute_corpus_run.
    Used by segment_into_passages (Passe B annotation) and enrich_passage (Phase D).
    None → graceful degradation to v0.43 behaviour.
    """
    from core.inference import detect_node_signals

    project_id = run.project_id

    if passage_ids is not None:        # the manifest decides what is read, and in which order
        by_id = {p.id: p for p in db.query(DocumentPassage).filter(DocumentPassage.id.in_(passage_ids or [-1])).all()}
        passages = [by_id[i] for i in passage_ids if i in by_id]
    else:
        from packages.documents.services.run_context_service import doc_passages
        passages = doc_passages(db, doc)
    if not passages:
        return {"signals_created": 0, "error": "no passages"}

    catalogs       = _build_doc_catalogs(db, run=run, prior_signals_context=prior_signals_context,
                                          target_dc_anchor=target_dc_anchor, base=base)
    doc_ctx_header = _build_doc_context_header(doc)

    signals_created = 0
    import time as _time
    from core.pipeline.signal_service import _prefix_fuse

    # When targeting a specific DC, prepend a focus directive to every passage header
    _dc_focus_prefix = ""
    if target_dc_anchor and catalogs.get("active_dc"):
        dc_info = catalogs["active_dc"][0] if catalogs["active_dc"] else {}
        _dc_focus_prefix = (
            f"\n⚡ FOCUSED PPSD SCAN — Target DC: {dc_info.get('id', target_dc_anchor)}"
            f" — {dc_info.get('label', '')}\n"
            f"Objective: detect signals across ALL FOUR PPSD dimensions "
            f"(People, Process, System, Data) that specifically affect THIS Data Capability.\n"
            f"DC description: {dc_info.get('desc', '')[:300]}\n"
            f"Anchor the dc_anchor_id of every signal you detect to: {target_dc_anchor}\n"
        )

    for _pidx, passage in enumerate(passages):
        _time.sleep(3)
        fused_content = _prefix_fuse(passage)

        # v0.44-revised: attach context_before (200 chars of previous passage)
        # so enrich_passage can inject it into the prompt.
        # This mirrors _inject_context_before in segment_service — reconstructed
        # at run time since context_before is not persisted to DB.
        if _pidx > 0:
            prev_content = passages[_pidx - 1].content or ""
            passage._context_before = prev_content[:200]
        else:
            passage._context_before = ""

        # Prepend DC focus directive to passage context
        effective_header = (_dc_focus_prefix + doc_ctx_header) if _dc_focus_prefix else doc_ctx_header

        raw_signals = detect_node_signals(
            passage=passage,
            doc=doc,
            existing_nodes=catalogs["existing_nodes"],
            active_dc=catalogs["active_dc"],
            available_dc=catalogs["available_dc"],
            glossary_collection=catalogs["glossary_collection"],
            api_key=api_key,
            doc_context_header=effective_header,
            passage_text_override=fused_content,
            ou_index=ou_index,
            tensions_index=tensions_index,
            glossary_index=glossary_index,
            dc_index=dc_index,
            rejected_signals=rejected_signals,      # ANA-03: negative examples
            skos_intermap_index=skos_intermap_index, # R-SEM-3: enterprise vocabulary bridge
            annotation_injection=(context.annotation(doc.id, passage.id) if context is not None else
                                  _get_passage_annotation_injection(
                                      db=db,
                                      project_id=project_id,
                                      doc_id=doc.id,
                                      passage_id=passage.id,
                                  )),
        )

        for s in raw_signals:
            description = s.get("description") or s.get("proposed_desc") or ""
            if not description.strip():
                continue

            raw_exc = (s.get("raw_excerpt") or "")[:500]

            from core.pipeline.signal_service import find_run_duplicate, merge_duplicate
            twin = find_run_duplicate(db, run.id, s)
            if twin is not None:                      # same fact already proposed in this run
                merge_duplicate(twin, [doc.id], s.get("signal_class"))
                continue

            sig = Signal(
                analysis_run_id=run.id,
                project_id=project_id,
                source_passage_id=passage.id,
                raw_excerpt=raw_exc,
                description=description,
                signal_class=s.get("signal_class"),
                temporality=s.get("temporality", "uncertain"),
                ppsd_dimension=component_and_lever(s.get("ppsd_dimension"))[0],
                lever=component_and_lever(s.get("ppsd_dimension"))[1],
                motivation=s.get("motivation", "constraint"),
                direction=s.get("direction", "uncertain"),
                # R-LLM-5: cap "high" confidence when evidence is sparse
                ai_confidence=_cap_ai_confidence(
                    s.get("ai_confidence", "low"), raw_exc
                ),
                temporal_status="active",
                frequency=1,
                source_document_ids=json.dumps([doc.id]),
                dc_anchor_id=s.get("dc_anchor_id") or (
                    s.get("existing_node_id") if s.get("target_level") == "DC" else None
                ),
                dc_candidates=json.dumps(s.get("dc_candidates") or []),
                glossary_terms_matched=json.dumps(s.get("glossary_terms_matched") or []),
                action_type=s.get("action_type") if s.get("action_type") in ("create", "enrich") else None,
                target_level=s.get("target_level") if s.get("target_level") in ("BT", "CC", "BP", "DC", "RE") else None,
                existing_node_id=s.get("existing_node_id"),
                existing_node_type=s.get("existing_node_type"),
                proposed_name=s.get("proposed_name"),
                proposed_desc=s.get("proposed_desc"),
                parent_node_id=s.get("parent_node_id"),
                status="shadow" if getattr(run, "is_shadow", False) else "proposed",   # V75-1: replays
                collection_run_id=run.collection_run_id,
                period_label=(run.collection_run.period_label
                              if run.collection_run_id and run.collection_run
                              else None),
                metadata_confidence=passage.metadata_confidence,
                discount_factor=0.5,
                assertion_type=s.get("assertion_type"),  # v0.39 — declarative|inferential|None
                # R-LLM-8: LLM provenance stamped by detect_node_signals
                llm_backend   = s.get("_llm_backend"),
                llm_model_id  = s.get("_llm_model_id"),
                llm_prompt_ver= s.get("_llm_prompt_ver"),
                **extract_node_assessment(s),
                **signal_times(s, doc),
            )
            db.add(sig)
            signals_created += 1

    db.flush()
    return {"signals_created": signals_created}



# ══════════════════════════════════════════════════════════════
# INTERNAL — prior context builder
# ══════════════════════════════════════════════════════════════

def _get_prior_signals_context(
    db: Session,
    *,
    run_id: int,
    project_id: int,
    max_signals: int = 30,
) -> list:
    """
    Return a compact list of signals already produced in this corpus run.

    Caps at max_signals to stay within prompt token budget.
    Prioritises: decision > risk > operational > contextual, then by DC anchor.
    """
    CLASS_PRIORITY = {"decision": 0, "risk": 1, "operational": 2, "contextual": 3}

    signals = (
        db.query(Signal)
        .filter(
            Signal.analysis_run_id == run_id,
            Signal.project_id == project_id,
            Signal.temporal_status != "superseded",
        )
        .all()
    )

    # Sort by class priority then id
    signals.sort(key=lambda s: (CLASS_PRIORITY.get(s.signal_class or "contextual", 9), s.id))
    signals = signals[:max_signals]

    return [
        {
            "id": s.id,
            "description": s.description,
            "signal_class": s.signal_class,
            "dc_anchor_id": s.dc_anchor_id,
            "target_level": s.target_level,
            "proposed_name": s.proposed_name,
            "direction": s.direction,
        }
        for s in signals
    ]


def _get_rejected_signals_context(
    db: Session,
    *,
    project_id: int,
    max_signals: int = 10,
) -> list:
    """
    ANA-03: Return the most recently rejected signals for this project.

    These are injected into the AI prompt as negative examples to reduce
    false positives in subsequent passages.
    Capped at max_signals (default 10) to keep token overhead minimal.
    """
    signals = (
        db.query(Signal)
        .filter(
            Signal.project_id == project_id,
            Signal.status == "rejected",
        )
        .order_by(Signal.id.desc())
        .limit(max_signals)
        .all()
    )
    return [
        {
            "description":    s.description,
            "ppsd_dimension": s.ppsd_dimension,
            "signal_class":   s.signal_class,
            "dc_anchor_id":   s.dc_anchor_id,
            "rejection_note": s.analyst_note or "",
        }
        for s in signals
    ]


# ══════════════════════════════════════════════════════════════
# INTERNAL — auto-merge pass
# ══════════════════════════════════════════════════════════════

def _auto_merge_pass(
    db: Session,
    *,
    run_id: int,
    project_id: int,
    confidence_threshold: float = 0.8,
) -> int:
    """
    Merge obvious duplicate signals: same (dc_anchor_id, ppsd_dimension, direction)
    within this run, where ai_confidence is above threshold. The signal class is not part
    of the key (V75-6): the canonical keeps the most significant class of the group.

    Keeps the signal with highest ai_confidence as canonical.
    Returns the number of signals superseded (merged away).
    """
    CONFIDENCE_ORDER = {"high": 2, "medium": 1, "low": 0}

    signals = (
        db.query(Signal)
        .filter(
            Signal.analysis_run_id == run_id,
            Signal.project_id == project_id,
            Signal.temporal_status == "active",
            Signal.dc_anchor_id.isnot(None),
        )
        .all()
    )

    # Group by (dc_anchor_id, ppsd_dimension, direction)
    groups: dict = {}
    for s in signals:
        key = (s.dc_anchor_id, s.ppsd_dimension, s.direction)
        groups.setdefault(key, []).append(s)

    merged_count = 0
    for key, group in groups.items():
        if len(group) < 2:
            continue

        # Only merge if ai_confidence is high enough (at least one high-confidence)
        max_conf = max(CONFIDENCE_ORDER.get(s.ai_confidence or "low", 0) for s in group)
        if max_conf < CONFIDENCE_ORDER.get("medium", 1):
            continue

        # Canonical = highest confidence, then earliest id
        group.sort(key=lambda s: (-CONFIDENCE_ORDER.get(s.ai_confidence or "low", 0), s.id))
        canonical = group[0]
        duplicates = group[1:]

        result = signal_service.merge_signals(
            db,
            project_id=project_id,
            canonical_id=canonical.id,
            duplicate_ids=[d.id for d in duplicates],
            merged_by="corpus_auto_merge",
        )
        if "merged" in result:
            merged_count += result["merged"]
            for d in duplicates:
                canonical.signal_class = stronger_class(canonical.signal_class, d.signal_class)

    return merged_count


# ══════════════════════════════════════════════════════════════
# STATUS
# ══════════════════════════════════════════════════════════════

def get_corpus_status(
    db: Session,
    *,
    run_id: int,
    project_id: int,
) -> Optional[dict]:
    """
    Return corpus run status with per-document signal breakdown (a replay counts its shadow signals).
    """
    run = analysis_service.get_run(db, run_id=run_id, project_id=project_id)
    if not run:
        return None
    if getattr(run, "is_shadow", False):
        from core.shadow import shadow_visible
        with shadow_visible(db):
            return _corpus_status(db, run, run_id, project_id)
    return _corpus_status(db, run, run_id, project_id)


def _corpus_status(db: Session, run, run_id: int, project_id: int) -> dict:

    doc_ids = safe_json_field(run.document_ids, default=[], expect_type=list)

    # PERF-01: pre-load all docs in one query
    _docs_map: dict = {
        d.id: d
        for d in db.query(ProjectDocument)
        .filter(ProjectDocument.id.in_(doc_ids))
        .all()
    } if doc_ids else {}

    # PERF-01: pre-load signal counts per document via a single GROUP BY query
    # Joins Signal → DocumentPassage to get per-doc counts without per-doc loops
    from sqlalchemy import func as _func
    _sig_counts_raw = (
        db.query(
            DocumentPassage.document_id,
            _func.count(Signal.id).label("sig_count"),
        )
        .join(Signal, Signal.source_passage_id == DocumentPassage.id)
        .filter(
            Signal.analysis_run_id == run_id,
            Signal.temporal_status != "superseded",
            DocumentPassage.document_id.in_(doc_ids),
        )
        .group_by(DocumentPassage.document_id)
        .all()
    ) if doc_ids else []
    _sig_counts: dict = {row.document_id: row.sig_count for row in _sig_counts_raw}

    per_doc = []
    for pos, doc_id in enumerate(doc_ids, start=1):
        doc = _docs_map.get(doc_id)  # PERF-01: dict lookup
        if not doc:
            per_doc.append({"position": pos, "doc_id": doc_id, "status": "missing"})
            continue

        sig_count = _sig_counts.get(doc_id, 0)  # PERF-01: pre-computed

        per_doc.append({
            "position": pos,
            "doc_id": doc_id,
            "title": doc.title or doc.filename,
            "document_maturity": doc.document_maturity,
            "corpus_order": doc.corpus_order,
            "doc_status": doc.status,
            "signals": sig_count,
        })

    # PERF-01: merge 3 Signal count queries into a single GROUP BY pass
    from sqlalchemy import case as _case, func as _sfunc
    _sig_summary = db.query(
        _sfunc.sum(_case((Signal.temporal_status != "superseded", 1), else_=0)).label("total"),
        _sfunc.sum(_case((Signal.temporal_status == "superseded", 1), else_=0)).label("superseded"),
        _sfunc.sum(_case((Signal.temporal_status == "tension", 1), else_=0)).label("tensions"),
    ).filter(Signal.analysis_run_id == run_id).one()
    # total_signals excludes superseded — consistent with the per-doc counts above
    # (which already filter temporal_status != 'superseded').
    total      = _sig_summary.total      or 0
    superseded = _sig_summary.superseded or 0
    tensions   = _sig_summary.tensions   or 0

    return {
        "run_id": run.id,
        "run_number": run.run_number,
        "label": run.label,
        "status": run.status,
        "document_count": len(doc_ids),
        "total_signals": total,
        "superseded_signals": superseded,
        "tensions": tensions,
        "per_doc": per_doc,
    }



def _read_by_flux_runs(db, project_id: int) -> set:
    """Ids of the documents a flux run of the project read (failed runs excepted)."""
    from core.models import AnalysisRun
    out: set = set()
    for (ids,) in db.query(AnalysisRun.document_ids).filter(AnalysisRun.project_id == project_id,
                                                            AnalysisRun.label.like("Flux — %"),
                                                            AnalysisRun.status != "failed").all():
        out.update(int(i) for i in safe_json_field(ids, default=[], expect_type=list) if str(i).isdigit())
    return out
