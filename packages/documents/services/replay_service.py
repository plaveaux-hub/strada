"""
replay_service — run replays, comparison report and promotion (V75-1 steps 3 and 5,
SPEC-arrival-journal-and-replay §6, decided 13 December 2026).

A replay is a **new shadow run** built from another run's manifest: same passages (in the same order, or in
written order), its own signals with the status ``shadow`` (core/shadow.py keeps them out of every analysis).

| Mode            | Passages                        | Context                     | LLM                       |
|-----------------|---------------------------------|-----------------------------|---------------------------|
| ``model``       | same, same order                | the original's snapshot     | the one configured now    |
| ``context``     | same, same order                | built now (glossary, DCs…)  | should be the original's  |
| ``chronological``| same set, written order        | built now                   | the one configured now    |

``resume`` is not a replay: it continues the interrupted run itself from its manifest and snapshot (its signals
are real signals of that run).

What a replay cannot hold fixed is reported, never hidden: a passage whose text changed since the original
(skipped, or read on its current text — the analyst chooses), another prompt version, and for ``context`` an LLM
other than the original's (the comparison then mixes both effects). Replays sample at temperature 0; a model can
still answer differently (batching, GPU, quantisation), which the report states.

Promotion copies one shadow signal into the original run as a ``proposed`` signal linked to it: the analyst then
arbitrates it as any other (DOM-DL P1).
"""
from __future__ import annotations

import json
import logging
from typing import Optional

from sqlalchemy.orm import Session

from core.ai_json import safe_json_field
from core.shadow import SHADOW, shadow_visible
from core.timeutil import utcnow

logger = logging.getLogger("strada.replay")

REPLAY_MODES = ("model", "context", "chronological")
ON_CHANGED = ("skip", "current")
LABEL_PREFIX = "Replay of #"
_NOT_COPIED = {"id", "analysis_run_id", "status", "promoted_from_id", "created_at", "validated_at", "validated_by",
               "reviewed_at", "reviewed_by", "analyst_note", "intensity"}


def _run(db: Session, project_id: int, run_id: int):
    from core.models import AnalysisRun
    run = db.query(AnalysisRun).filter(AnalysisRun.id == run_id, AnalysisRun.project_id == project_id).first()
    if run is None:
        raise ValueError("Run not found.")
    return run


def plan(db: Session, *, project_id: int, run_id: int) -> dict:
    """What a replay of this run would read: passage count, the passages whose text changed or disappeared
    since, whether a context snapshot exists, and the prompt version then and now."""
    from core.models import AnalysisRunContextSnapshot, DocumentPassage
    from packages.documents.services import run_context_service as rcs
    run = _run(db, project_id, run_id)
    manifest = rcs.get_manifest(db, run.id)
    if manifest is None:
        return {"replayable": False, "reason": "This run did not record what it read (it ran before v0.75): it cannot "
                                               "be replayed. Re-run it once: the new run can be."}
    rows = rcs.manifest_passages(manifest)
    found = {p.id: p for p in db.query(DocumentPassage).filter(
        DocumentPassage.id.in_([r[0] for r in rows] or [-1])).all()}
    changed, missing = [], []
    for pid, did, h in rows:
        p = found.get(pid)
        if p is None:
            missing.append(pid)
        elif rcs.passage_hash(p) != h:
            changed.append(pid)
    now_ver = rcs.prompt_version()
    return {"replayable": bool(rows) and not run.is_shadow, "run_id": run.id, "passages": len(rows),
            "changed": changed, "missing": missing, "order_rule": manifest.order_rule,
            "has_snapshot": db.get(AnalysisRunContextSnapshot, run.id) is not None,
            "prompt_ver": manifest.prompt_ver, "prompt_ver_now": now_ver,
            "prompt_changed": bool(manifest.prompt_ver and now_ver and manifest.prompt_ver != now_ver),
            "llm": safe_json_field(manifest.llm, default={}, expect_type=dict),
            "llm_now": rcs.llm_profile(db), "processed": manifest.processed or 0,
            "engine": rcs.engine_of(manifest),
            "resumable": (rcs.engine_of(manifest) == "corpus" and run.status in ("failed", "cancelled")
                          and (manifest.processed or 0) < len(rows))}


def create_replay(db: Session, *, project_id: int, run_id: int, mode: str, user_id: int,
                  on_changed: str = "skip"):
    """Create the shadow run of a replay and its manifest. Returns the new run (pending)."""
    from core.models import AnalysisRunManifest
    from packages.documents.services import analysis_service
    from packages.documents.services import run_context_service as rcs
    if mode not in REPLAY_MODES:
        raise ValueError(f"Unknown replay mode. Allowed: {', '.join(REPLAY_MODES)}.")
    if on_changed not in ON_CHANGED:
        raise ValueError("on_changed must be 'skip' or 'current'.")
    p = plan(db, project_id=project_id, run_id=run_id)
    if not p.get("replayable"):
        raise ValueError(p.get("reason") or "This run cannot be replayed.")
    if mode == "model" and not p["has_snapshot"]:
        raise ValueError("This run has no context snapshot: only a 'context' or 'chronological' replay is possible.")
    src = _run(db, project_id, run_id)
    manifest = rcs.get_manifest(db, src.id)
    rows = rcs.manifest_passages(manifest)
    gone = set(p["missing"]) | (set(p["changed"]) if on_changed == "skip" else set())
    kept = [r for r in rows if r[0] not in gone]
    if not kept:
        raise ValueError("Every passage of the run changed or disappeared since: nothing left to replay.")
    order = manifest.order_rule
    if mode == "chronological":
        kept, order = _written_order(db, kept), "written_asc"
    replay = analysis_service.create_run(db, project_id=project_id, launched_by=user_id,
                                         label=f"{LABEL_PREFIX}{src.run_number} ({mode})",
                                         description=f"Shadow replay of run #{src.run_number}, mode {mode}.")
    doc_ids = list(dict.fromkeys(r[1] for r in kept))
    replay.document_ids, replay.document_count = json.dumps(doc_ids), len(doc_ids)
    replay.is_shadow, replay.replay_of_id = True, src.id
    replay.collection_run_id, replay.analysis_mode = src.collection_run_id, src.analysis_mode
    replay.target_entities = src.target_entities
    db.flush()
    notes = {str(pid): {"changed_since_original": True, "read_on": "current text"}
             for pid in p["changed"] if on_changed == "current"}
    db.add(AnalysisRunManifest(
        run_id=replay.id, passages=json.dumps([[pid, did, h] for pid, did, h in kept]), order_rule="replay"
        if order != "written_asc" else order, llm=json.dumps(rcs.llm_profile(db), default=str),
        prompt_ver=rcs.prompt_version(), context_hashes=manifest.context_hashes if mode == "model" else None,
        replay_of=src.id, replay_mode=mode, processed=0, passage_notes=json.dumps(notes) if notes else None))
    db.commit()
    return replay


def _written_order(db: Session, rows: list) -> list:
    from core.models import ProjectDocument
    from packages.documents.services import run_context_service as rcs
    docs = {d.id: d for d in db.query(ProjectDocument).filter(ProjectDocument.id.in_({r[1] for r in rows})).all()}
    position = {r[0]: i for i, r in enumerate(rows)}
    return sorted(rows, key=lambda r: (rcs.written_key(docs[r[1]]) if r[1] in docs else "~", position[r[0]]))


def execute_replay(db: Session, *, project_id: int, replay_id: int, api_key: str) -> dict:
    """Run a replay: a model replay re-injects the original's context snapshot, the others build it now."""
    from packages.documents.services import corpus_service
    from packages.documents.services import run_context_service as rcs
    replay = _run(db, project_id, replay_id)
    manifest = rcs.get_manifest(db, replay.id)
    if not replay.is_shadow or manifest is None or not manifest.replay_mode:
        raise ValueError("Not a replay.")
    if manifest.replay_mode == "model":
        ctx = rcs.SnapshotContext(db, manifest.replay_of, replay)
    else:
        ctx = rcs.LiveContext(db, replay)
    return _or_failed(db, replay, corpus_service.execute_corpus_run(
        db, run_id=replay.id, project_id=project_id, api_key=api_key, context=ctx))


def _or_failed(db: Session, run, out: dict) -> dict:
    """A run the engine refused to start is marked failed with the reason: it must not stay pending for ever."""
    if out.get("error") and run.status == "pending":
        run.status, run.error_message = "failed", str(out["error"])[:500]
        db.commit()
    return out


# ── re-run ───────────────────────────────────────────────────────────────────

def origin_of(db: Session, run):
    """The run a chain of re-runs started from (labels "Re-run of #N"): it holds the collection, mode and target."""
    import re
    from core.models import AnalysisRun
    seen = set()
    while run.id not in seen:
        seen.add(run.id)
        m = re.match(r"Re-run of #(\d+)$", run.label or "")
        if not m or run.collection_run_id or run.analysis_mode:
            break
        src = db.query(AnalysisRun).filter(AnalysisRun.project_id == run.project_id,
                                           AnalysisRun.run_number == int(m.group(1))).first()
        if src is None:
            break
        run = src
    return run


def is_corpus_run(run) -> bool:
    """Launched by the corpus engine (Corpus screen, PPSD scan, flux), not by the single-pass engine."""
    return bool(run.collection_run_id or run.analysis_mode or (run.label or "").startswith("Flux — "))


def create_rerun(db: Session, *, source, user_id: int):
    """A new run over the same documents, by the same engine and with the same collection, mode, filter and target
    as the run it repeats. Until 24 December 2026 a corpus run was re-run by the single-pass engine, which reads
    without the organisation's units, the DC graph, the active tensions and the collection."""
    from core.models import AnalysisRun
    from packages.documents.services import run_context_service as rcs
    origin = origin_of(db, source)
    corpus = is_corpus_run(origin)
    if not corpus:
        m = rcs.get_manifest(db, origin.id)
        corpus = m is not None and rcs.engine_of(m) == "corpus"
    last = db.query(AnalysisRun.run_number).filter(AnalysisRun.project_id == source.project_id).order_by(
        AnalysisRun.run_number.desc()).first()
    run = AnalysisRun(project_id=source.project_id, launched_by=user_id, run_number=(last[0] if last else 0) + 1,
                      label=f"Re-run of #{source.run_number}", description=source.description,
                      document_ids=source.document_ids, document_count=source.document_count,
                      passage_count=source.passage_count, matrix_type=source.matrix_type, status="pending",
                      collection_run_id=origin.collection_run_id, doc_type_filter=origin.doc_type_filter,
                      target_entities=origin.target_entities or _scan_target(db, origin),
                      analysis_mode=origin.analysis_mode or ("signal_detection" if corpus else None))
    db.add(run)
    db.flush()
    return run, corpus


def _scan_target(db: Session, origin) -> Optional[str]:
    """PPSD scans launched before the target was kept on the run: read it back from the label."""
    import re
    from core.models import DOMNode
    m = re.match(r"PPSD Scan — (.+) \[[^\]]*\] — ", origin.label or "")
    node = db.query(DOMNode.id).filter(DOMNode.label_en == m.group(1)).first() if m else None
    return json.dumps([node[0]]) if node else None


def execute_rerun(db: Session, *, run_id: int, corpus: bool, api_key: str) -> dict:
    from core.models import AnalysisRun
    run = db.get(AnalysisRun, run_id)
    if corpus:
        from packages.documents.services import corpus_service
        return _or_failed(db, run, corpus_service.execute_corpus_run(
            db, run_id=run.id, project_id=run.project_id, api_key=api_key))
    from core.inference import execute_analysis_run
    out = execute_analysis_run(db=db, run=run, api_key=api_key)
    db.commit()
    return out


def resume(db: Session, *, project_id: int, run_id: int, api_key: str) -> dict:
    """Continue an interrupted run from its manifest (after the last committed document), with its own context."""
    from packages.documents.services import corpus_service
    from packages.documents.services import run_context_service as rcs
    run = _run(db, project_id, run_id)
    p = plan(db, project_id=project_id, run_id=run_id)
    if not p.get("resumable"):
        raise ValueError("Only a failed or cancelled run with passages left can be resumed.")
    run.status, run.cancel_requested, run.error_message = "pending", False, None
    db.commit()
    ctx = rcs.SnapshotContext(db, run.id, run) if p["has_snapshot"] else rcs.LiveContext(db, run)
    return _or_failed(db, run, corpus_service.execute_corpus_run(
        db, run_id=run.id, project_id=project_id, api_key=api_key, context=ctx))


def replays_of(db: Session, *, project_id: int, run_id: int) -> list:
    from core.models import AnalysisRun, AnalysisRunManifest
    rows = (db.query(AnalysisRun, AnalysisRunManifest)
            .outerjoin(AnalysisRunManifest, AnalysisRunManifest.run_id == AnalysisRun.id)
            .filter(AnalysisRun.project_id == project_id, AnalysisRun.replay_of_id == run_id)
            .order_by(AnalysisRun.id.desc()).all())
    return [{"id": r.id, "run_number": r.run_number, "status": r.status, "mode": m.replay_mode if m else None,
             "signals": r.signals_created or 0, "created_at": r.created_at} for r, m in rows]


# ── comparison report (§6.1) ─────────────────────────────────────────────────

def _signals(db: Session, run_id: int) -> list:
    from core.models import Signal
    with shadow_visible(db):
        return db.query(Signal).filter(Signal.analysis_run_id == run_id).order_by(Signal.id).all()


def _keys(s) -> set:
    from core.pipeline.signal_service import _dup_keys
    return {(s.source_passage_id, k) for k in _dup_keys(s.target_level, s.dc_anchor_id or s.existing_node_id,
                                                        s.proposed_name, s.ppsd_dimension, s.direction,
                                                        s.raw_excerpt)}


def _side(run, manifest, sigs: list) -> dict:
    usage = safe_json_field(manifest.usage if manifest else None, default={}, expect_type=dict)
    secs = ((run.completed_at - run.started_at).total_seconds()
            if run.completed_at and run.started_at else None)
    return {"id": run.id, "run_number": run.run_number, "label": run.label, "status": run.status,
            "shadow": bool(run.is_shadow), "signals": len(sigs),
            "duplicates_merged": sum(max(0, (s.frequency or 1) - 1) for s in sigs),
            "unanchored_dc": sum(1 for s in sigs if s.target_level == "DC" and not s.dc_anchor_id),
            "llm": safe_json_field(manifest.llm if manifest else None, default={}, expect_type=dict),
            "prompt_ver": manifest.prompt_ver if manifest else None, "mode": manifest.replay_mode if manifest else None,
            "calls": usage.get("calls"), "tokens_in": usage.get("tokens_in"), "tokens_out": usage.get("tokens_out"),
            "retries": usage.get("retries", 0), "seconds": round(secs) if secs is not None else None}


def compare(db: Session, *, project_id: int, run_a: int, run_b: int) -> dict:
    """Model comparison of two runs over the same passages: signals matched on (passage, the duplicate-merge key),
    counts only in A / only in B / in both, agreement on class, confidence and assertion type where matched, and per
    run the duplicates merged, unanchored DC proposals, tokens, retries and time. Distributions, not identity."""
    from packages.documents.services import run_context_service as rcs
    a, b = _run(db, project_id, run_a), _run(db, project_id, run_b)
    ma, mb = rcs.get_manifest(db, a.id), rcs.get_manifest(db, b.id)
    pa = {r[0] for r in rcs.manifest_passages(ma)}
    pb = {r[0] for r in rcs.manifest_passages(mb)}
    common = pa & pb if pa and pb else set()
    sa = [s for s in _signals(db, a.id) if not common or s.source_passage_id in common]
    sb = [s for s in _signals(db, b.id) if not common or s.source_passage_id in common]
    index: dict = {}
    for s in sb:
        for k in _keys(s):
            index.setdefault(k, s)
    pairs, used = [], set()
    for s in sa:
        twin = next((index[k] for k in _keys(s) if k in index and index[k].id not in used), None)
        if twin is not None:
            used.add(twin.id)
            pairs.append((s, twin))
    only_a = [s for s in sa if all(s is not x for x, _ in pairs)]
    only_b = [s for s in sb if s.id not in used]

    def agree(field):
        return sum(1 for x, y in pairs if getattr(x, field) == getattr(y, field))
    n = len(pairs)
    return {
        "a": _side(a, ma, sa), "b": _side(b, mb, sb), "common_passages": len(common),
        "both": n, "only_a": len(only_a), "only_b": len(only_b),
        "agreement": {f: {"same": agree(f), "of": n} for f in ("signal_class", "ai_confidence", "assertion_type")},
        "examples": {"only_a": [_brief(s) for s in only_a[:15]], "only_b": [_brief(s) for s in only_b[:15]]},
        "warnings": _warnings(ma, mb),
        "note": "Small differences are expected even at temperature 0 (batching, GPU, quantisation, model version).",
    }


def _brief(s) -> dict:
    return {"id": s.id, "passage": s.source_passage_id, "dc": s.dc_anchor_id, "dimension": s.ppsd_dimension,
            "direction": s.direction, "class": s.signal_class, "status": s.status,
            "description": (s.description or "")[:220]}


def rcs_engine(manifest) -> str:
    from packages.documents.services.run_context_service import engine_of
    return engine_of(manifest)


def _warnings(ma, mb) -> list:
    out = []
    if ma and mb and ma.prompt_ver and mb.prompt_ver and ma.prompt_ver != mb.prompt_ver:
        out.append("The two runs used different prompt versions.")
    if ma and mb and rcs_engine(ma) != rcs_engine(mb):
        out.append("The original ran on the single-pass engine, with a smaller context than a replay: part of the "
                   "difference comes from the context, not from the model.")
    for m in (ma, mb):
        if m is None:
            continue
        notes = safe_json_field(m.passage_notes, default={}, expect_type=dict)
        changed = sum(1 for v in notes.values() if v.get("changed_since_original"))
        if changed:
            out.append(f"{changed} passage(s) changed since the original were read on their current text.")
        if m.replay_mode == "context":
            la = safe_json_field(ma.llm if ma else None, default={}, expect_type=dict)
            lb = safe_json_field(mb.llm if mb else None, default={}, expect_type=dict)
            if (la.get("backend"), la.get("model")) != (lb.get("backend"), lb.get("model")):
                out.append("A context replay ran on another LLM than the original: the comparison mixes both effects.")
    return list(dict.fromkeys(out))


# ── promotion ────────────────────────────────────────────────────────────────

def promote(db: Session, *, project_id: int, signal_id: int, user_id: Optional[int] = None):
    """Copy a shadow signal into the original run as a proposed signal linked to it. Promoting twice is refused."""
    from core.models import AnalysisRun, Signal
    with shadow_visible(db):
        s = db.query(Signal).filter(Signal.id == signal_id, Signal.project_id == project_id).first()
        if s is None or s.status != SHADOW:
            raise ValueError("Only a signal of a replay can be promoted.")
        if db.query(Signal).filter(Signal.promoted_from_id == s.id).first() is not None:
            raise ValueError("This signal was already promoted.")
        replay = db.get(AnalysisRun, s.analysis_run_id)
        if replay is None or not replay.replay_of_id:
            raise ValueError("The replay of this signal no longer exists.")
    fields = {c.key: getattr(s, c.key) for c in Signal.__table__.columns if c.key not in _NOT_COPIED}
    fields.update(project_id=project_id, analysis_run_id=replay.replay_of_id, status="proposed",
                  promoted_from_id=s.id, created_at=utcnow())
    copy = Signal(**fields)
    db.add(copy)
    db.commit()
    logger.info("shadow signal %d promoted to signal %d (run %d) by user %s", s.id, copy.id, replay.replay_of_id,
                user_id)
    return copy
