"""
The Semantic Engineer's journey (REVIEW-semantic-engineer-journey-2026-12-14, S3–S10).

What waits for the semantic engineer (vocabulary work), the health of the semantic layer and its trend per run, the
effect of an alignment act (a SKOS mapping), the calibration sample behind precision and recall, governed scoring
thresholds, unrecognised terms found in the project's passages, relations proposed from definitions, and
milestones. Quality, never volume: nothing counts terms created or mappings accepted.
"""
from __future__ import annotations

import re
from collections import Counter
from typing import Optional

from sqlalchemy import or_, true
from sqlalchemy.orm import Session

from core.ai_json import safe_json_field

TENANT = "default"                      # the glossary's existing single-tenant value (no new tenant field)
MIN_DECIDED, MIN_REJECTED = 30, 5       # below this, precision is not measured
SCORING_PREFIX = "dom_dl.signal_scoring."
GOVERNED_THRESHOLDS = {"threshold_alert": 75, "threshold_suggest": 50}
COMPONENTS = ("people", "process", "system", "data")


# ── shared reads ─────────────────────────────────────────────────────────────

def _active_anchors(db: Session, project_id: int) -> list:
    from core.models import DOMActivation
    return [a for (a,) in db.query(DOMActivation.dom_node_id).filter(DOMActivation.project_id == project_id,
                                                                     DOMActivation.active == True).all()]  # noqa: E712


def _validated_mappings(db: Session, project_id: int) -> dict:
    """{DOM DC: best discount} of the validated, active SKOS inter-mappings."""
    from core.models import SKOSInterMapping
    out = {}
    for src, disc in (db.query(SKOSInterMapping.source_id, SKOSInterMapping.discount_factor)
                      .filter(SKOSInterMapping.project_id == project_id, SKOSInterMapping.validated == True,  # noqa: E712
                              SKOSInterMapping.status == "active").all()):
        out[src] = max(out.get(src, 0.0), float(disc or 0.5))
    return out


def _unanchored(db: Session, project_id: int, status: tuple) -> list:
    """Signals about a capability (DC level) that carry neither an anchor nor a native."""
    from core.models import Signal, SignalDCTarget
    targeted = db.query(SignalDCTarget.signal_id)
    return (db.query(Signal).filter(Signal.project_id == project_id, Signal.target_level == "DC",
                                    Signal.dc_anchor_id.is_(None), Signal.status.in_(status),
                                    Signal.temporal_status != "superseded", ~Signal.id.in_(targeted))
            .order_by(Signal.id.desc()).all())


def _project_terms(db: Session, project_id: int):
    from core.models import GlossaryTerm
    from packages.glossary.services.domain_service import get_project_domains
    domains = get_project_domains(db, project_id)
    q = db.query(GlossaryTerm).filter(GlossaryTerm.status != "archived")
    if domains:
        q = q.filter(GlossaryTerm.domain.in_(domains))
    return q, domains


def calibration_sample(db: Session, project_id: int) -> dict:
    """{"decided", "validated", "rejected", "enough"} — the arbitrations precision rests on (S3)."""
    from sqlalchemy import inspect, text
    counts = Counter()
    if "signal_calibration_log" in inspect(db.get_bind()).get_table_names():
        for decision, n in db.execute(text("SELECT decision, COUNT(*) FROM signal_calibration_log "
                                           "WHERE project_id = :p GROUP BY decision"), {"p": project_id}).fetchall():
            counts[decision] = n
    decided = counts["validated"] + counts["rejected"]
    return {"decided": decided, "validated": counts["validated"], "rejected": counts["rejected"],
            "logged": sum(counts.values()), "enough": decided >= MIN_DECIDED and counts["rejected"] >= MIN_REJECTED,
            "precision": round(100 * counts["validated"] / decided) if decided else None}


# ── S4: what waits for the semantic engineer ─────────────────────────────────

def work(db: Session, project_id: int, limit: int = 50) -> dict:
    """Validated signals without anchor, waiting "new DC" proposals, anchors to check (V75-4), active capabilities
    without validated SKOS mapping, natives with components not recorded, terms without relations, missing
    translations."""
    from core.models import DCMapping, DCNative, DOMNode, GlossaryRelation, GlossaryTerm
    unanchored = _unanchored(db, project_id, ("validated", "reformulated"))
    waiting = _unanchored(db, project_id, ("proposed",))
    anchors = _active_anchors(db, project_id)
    mapped = _validated_mappings(db, project_id)
    labels = {n.id: n.label_en for n in db.query(DOMNode).filter(DOMNode.id.in_(anchors)).all()} if anchors else {}
    unmapped = sorted((a for a in anchors if a not in mapped), key=lambda a: labels.get(a, a))
    natives = []
    for m, n in (db.query(DCMapping, DCNative).join(DCNative, DCMapping.native_id == DCNative.id)
                 .filter(DCMapping.project_id == project_id).all()):
        missing = [c for c in COMPONENTS if getattr(m, f"covers_{c}") is None]
        if missing:
            natives.append({"native": n.name, "native_id": n.id, "anchor": m.dom_dc_id, "missing": missing})
    q, domains = _project_terms(db, project_id)
    related = {i for (i,) in db.query(GlossaryRelation.source_term_id).all()} | \
              {i for (i,) in db.query(GlossaryRelation.target_term_id).all()}
    lonely_q = q.filter(GlossaryTerm.principal_term_id.is_(None), ~GlossaryTerm.id.in_(related) if related else true())
    choices = sorted(({"id": a, "label": labels.get(a, a)} for a in anchors), key=lambda c: c["label"])
    from packages.documents.services.anchor_check_service import project_flags
    flags, flags_total = project_flags(db, project_id, limit)
    native_choices = [{"id": n.id, "label": n.name} for n in
                      db.query(DCNative).filter(DCNative.project_id == project_id).order_by(DCNative.name).all()]
    return {"unanchored": [_sig_row(s) for s in unanchored[:limit]], "unanchored_total": len(unanchored),
            "waiting": [_sig_row(s) for s in waiting[:limit]], "waiting_total": len(waiting),
            "unmapped": [{"id": a, "label": labels.get(a, a)} for a in unmapped[:limit]],
            "unmapped_total": len(unmapped), "natives": natives,
            "lonely_total": lonely_q.count(), "lonely": lonely_q.order_by(GlossaryTerm.term).limit(20).all(),
            "translations": _translation_gaps(db, project_id), "domains": domains,
            "anchor_choices": choices, "native_choices": native_choices,
            "flags": flags, "flags_total": flags_total, "runs": _runs_to_align(db, project_id)}


def _runs_to_align(db: Session, project_id: int) -> list:
    """Runs with signals waiting for arbitration whose alignment is not settled, newest first."""
    from core.models import AnalysisRun
    from packages.documents.services.anchor_check_service import alignment_by_run
    al = {k: v for k, v in alignment_by_run(db, project_id).items() if v["state"] != "aligned"}
    runs = {r.id: r for r in db.query(AnalysisRun).filter(AnalysisRun.id.in_(list(al))).all()} if al else {}
    return [{"id": i, "run": (runs[i].label or f"#{runs[i].run_number}") if i in runs else f"#{i}",
             "state": a["state"], "flags": a["flags"], "new_dc": a["new_dc"], "waiting": a["waiting"]}
            for i, a in sorted(al.items(), key=lambda kv: -(kv[0] or 0))]


def _sig_row(s) -> dict:
    cands = safe_json_field(s.dc_candidates, default=[], expect_type=list)
    ids = [c.get("id") if isinstance(c, dict) else c for c in cands][:3]
    return {"id": s.id, "run_id": s.analysis_run_id, "name": s.proposed_name or "",
            "description": (s.description or "")[:200], "dimension": s.ppsd_dimension or "",
            "status": s.status, "candidates": [i for i in ids if i]}


def _translation_gaps(db: Session, project_id: int) -> list:
    """[{"lang", "pct"}] of the languages below 100 % (empty when the coverage cannot be read)."""
    from packages.glossary.services.translation_service import get_translation_coverage
    try:
        cov = get_translation_coverage(db, project_id=project_id)
    except Exception:  # noqa: BLE001 — a project without glossary domains has no coverage to show
        return []
    return [{"lang": k, "pct": v.get("pct", 0)} for k, v in sorted((cov or {}).get("per_lang", {}).items())
            if (v or {}).get("pct", 0) < 100]


# ── S5: health of the semantic layer ─────────────────────────────────────────

def health(db: Session, project_id: int) -> dict:
    """Anchoring, grounding, SKOS coverage, discount, relations, calibration sample — and the trend per run."""
    from core.models import GlossaryRelation, GlossaryTerm, Signal
    sigs = (db.query(Signal).filter(Signal.project_id == project_id, Signal.status.in_(("validated", "reformulated")),
                                    Signal.temporal_status != "superseded").all())
    dc_sigs = [s for s in sigs if s.target_level == "DC"]
    unanchored = {s.id for s in _unanchored(db, project_id, ("validated", "reformulated"))}
    anchors = _active_anchors(db, project_id)
    mapped = _validated_mappings(db, project_id)
    covered = [a for a in anchors if a in mapped]
    q, _ = _project_terms(db, project_id)
    terms = q.filter(GlossaryTerm.principal_term_id.is_(None)).count()
    rel_ids = {i for (i,) in db.query(GlossaryRelation.source_term_id).all()} | \
              {i for (i,) in db.query(GlossaryRelation.target_term_id).all()}
    with_rel = q.filter(GlossaryTerm.id.in_(rel_ids)).count() if rel_ids else 0
    return {
        "anchored": _pct(len(dc_sigs) - len(unanchored), len(dc_sigs)), "unanchored": len(unanchored),
        "grounded": _pct(sum(1 for s in sigs if _grounded(s)), len(sigs)),
        "skos_coverage": _pct(len(covered), len(anchors)), "skos_covered": len(covered), "active": len(anchors),
        "discount": round(sum(mapped.get(a, 0.5) for a in anchors) / len(anchors), 2) if anchors else None,
        "terms": terms, "terms_related": _pct(with_rel, terms),
        "calibration": calibration_sample(db, project_id), "trend": _trend(db, project_id, sigs, unanchored),
    }


def _pct(n: int, d: int) -> Optional[int]:
    return round(100 * n / d) if d else None


def _grounded(sig) -> bool:
    return bool(safe_json_field(sig.glossary_terms_matched, default=[], expect_type=list))


def _trend(db: Session, project_id: int, sigs: list, unanchored: set) -> list:
    """Per corpus run (the last eight): signals kept, share grounded, share of DC signals anchored."""
    from core.models import AnalysisRun
    runs = (db.query(AnalysisRun).filter(AnalysisRun.project_id == project_id)
            .order_by(AnalysisRun.id.desc()).limit(8).all())
    out = []
    for r in reversed(runs):
        mine = [s for s in sigs if s.analysis_run_id == r.id]
        dc = [s for s in mine if s.target_level == "DC"]
        out.append({"run": r.label or f"#{r.run_number}", "kept": len(mine),
                    "grounded": _pct(sum(1 for s in mine if _grounded(s)), len(mine)),
                    "anchored": _pct(sum(1 for s in dc if s.id not in unanchored), len(dc))})
    return out


# ── S6: the effect of a SKOS mapping ─────────────────────────────────────────

def mapping_effect(db: Session, project_id: int, dc_id: str, discount_before: float) -> dict:
    """What a mapping arbitration changed on its DOM capability: discount, SDRI amplification and the signals
    that now count at that weight."""
    from core.models import DOMNode, Signal
    after = _validated_mappings(db, project_id).get(dc_id, 0.5)
    n = (db.query(Signal).filter(Signal.project_id == project_id, Signal.dc_anchor_id == dc_id,
                                 Signal.status.in_(("validated", "reformulated")),
                                 Signal.temporal_status != "superseded").count())
    node = db.get(DOMNode, dc_id)
    return {"dc": dc_id, "label": node.label_en if node else dc_id, "before": round(discount_before, 2),
            "after": round(after, 2), "amp_before": round(2 - discount_before, 2), "amp_after": round(2 - after, 2),
            "signals": n}


def discount_of(db: Session, project_id: int, dc_id: str) -> float:
    return _validated_mappings(db, project_id).get(dc_id, 0.5)


# ── S8: governed scoring thresholds ──────────────────────────────────────────

def thresholds(db: Session) -> dict:
    from core.models import get_setting
    out = {}
    for key, default in GOVERNED_THRESHOLDS.items():
        try:
            out[key] = int(float(get_setting(db, SCORING_PREFIX + key, str(default)) or default))
        except (TypeError, ValueError):
            out[key] = default
    return out


def change_threshold(db: Session, project_id: int, *, key: str, value, reason: str, user) -> dict:
    """Change a scoring threshold only with a written reason and a measured sample; journalled. The thresholds are
    application-wide (AppSettings): every project's next corpus run uses them."""
    from core.auth import log_action
    from core.models import set_setting
    if key not in GOVERNED_THRESHOLDS:
        raise ValueError("Unknown threshold.")
    try:
        new = int(value)
    except (TypeError, ValueError):
        raise ValueError("A threshold is a whole number between 0 and 100.") from None
    if not 0 <= new <= 100:
        raise ValueError("A threshold is a whole number between 0 and 100.")
    reason = (reason or "").strip()
    if len(reason) < 15:
        raise ValueError("Say why, from the precision figures (at least 15 characters).")
    sample = calibration_sample(db, project_id)
    if not sample["enough"]:
        raise ValueError(f"Not enough evidence: {sample['decided']} arbitrations and {sample['rejected']} rejections "
                         f"(at least {MIN_DECIDED} and {MIN_REJECTED} are needed).")
    cur = thresholds(db)
    if key == "threshold_suggest" and new >= cur["threshold_alert"] or \
            key == "threshold_alert" and new <= cur["threshold_suggest"]:
        raise ValueError("The alert threshold must stay above the suggestion threshold.")
    set_setting(db, SCORING_PREFIX + key, str(new))
    log_action(db, user, "updated",
               f"Scoring threshold {key}: {cur[key]} → {new}. Reason: {reason} "
               f"(precision {sample['precision']} % on {sample['decided']} arbitrations, {sample['rejected']} rejections)",
               entity_type="calibration_threshold", entity_id=key, project_id=project_id)
    db.commit()
    return {"key": key, "before": cur[key], "after": new}


def threshold_history(db: Session, limit: int = 20) -> list:
    from core.models import AuditLog
    return (db.query(AuditLog).filter(AuditLog.entity_type == "calibration_threshold")
            .order_by(AuditLog.id.desc()).limit(limit).all())


# ── S9: unrecognised terms ───────────────────────────────────────────────────

_ACRONYM = re.compile(r"\b[A-Z][A-Z0-9&]{1,7}\b")
_PHRASE = re.compile(r"\b[A-Z][a-z]+(?:[ -][A-Z][a-z]+){1,3}\b")
_STOP = {"The", "This", "That", "These", "Those", "Our", "We", "In", "On", "For", "And", "But", "If", "As", "At",
         "By", "To", "Of", "From", "With", "When", "Where", "While", "All", "Each", "Le", "La", "Les", "Un", "Une",
         "Des", "Du", "Dans", "Pour", "Sur", "Avec", "Par", "Nous", "Il", "Elle", "Ce", "Cette"}
_SKIP_ACRONYMS = {"OK", "AM", "PM", "NB", "PS", "RE", "FW", "TR", "CC", "BCC", "PDF", "URL", "HTTP", "HTTPS",
                  "EUR", "USD", "TBD", "FYI", "II", "III", "IV", "VI"}


def unrecognised_terms(db: Session, project_id: int, *, min_freq: int = 3, min_docs: int = 2, limit: int = 60,
                       max_passages: int = 6000) -> list:
    """Acronyms and capitalised phrases recurring in the project's passages that are no glossary term, alias or
    abbreviation: [{"term", "kind", "freq", "docs", "example"}], most frequent first."""
    from core.models import DocumentPassage, GlossaryTerm, ProjectDocument
    known = set()
    for term, abbr in db.query(GlossaryTerm.term, GlossaryTerm.abbreviation).all():
        known.add((term or "").strip().lower())
        if abbr:
            known.add(abbr.strip().lower())
    rows = (db.query(DocumentPassage.document_id, DocumentPassage.content)
            .join(ProjectDocument, DocumentPassage.document_id == ProjectDocument.id)
            .filter(ProjectDocument.project_id == project_id)
            .order_by(DocumentPassage.id.desc()).limit(max_passages).all())
    freq, docs, example, kind = Counter(), {}, {}, {}
    for doc_id, content in rows:
        text = content or ""
        found = [(m.group(0), "acronym") for m in _ACRONYM.finditer(text) if m.group(0) not in _SKIP_ACRONYMS]
        found += [(p, "phrase") for p in (m.group(0) for m in _PHRASE.finditer(text))
                  if p.split()[0] not in _STOP]
        for t, k in found:
            if t.lower() in known:
                continue
            freq[t] += 1
            docs.setdefault(t, set()).add(doc_id)
            kind[t] = k
            if t not in example:
                i = text.find(t)
                example[t] = text[max(0, i - 80): i + len(t) + 80].replace("\n", " ").strip()
    out = [{"term": t, "kind": kind[t], "freq": n, "docs": len(docs[t]), "example": example[t]}
           for t, n in freq.items() if n >= min_freq and len(docs[t]) >= min_docs]
    out.sort(key=lambda x: (-x["docs"], -x["freq"], x["term"]))
    return out[:limit]


def promote(db: Session, project_id: int, *, term: str, kind: str, user_id: int):
    """Promote an unrecognised term to a draft glossary term in the project's first glossary domain."""
    from core.models import GlossaryTerm
    from packages.glossary.services.term_service import create_term
    term = (term or "").strip()
    if not term or len(term) > 120:
        raise ValueError("Give the term to promote.")
    if db.query(GlossaryTerm).filter(or_(GlossaryTerm.term.ilike(term), GlossaryTerm.abbreviation.ilike(term))).first():
        raise ValueError("This term is already in the glossary.")
    _, domains = _project_terms(db, project_id)
    acronym = kind == "acronym"
    t = create_term(db, tenant_id=TENANT, term=term, term_type="acronym" if acronym else "vocabulary",
                    abbreviation=term if acronym else None, domain=domains[0] if domains else None,
                    created_by=user_id)
    db.commit()
    return t


# ── S10: relations proposed from definitions, milestones ─────────────────────

def proposed_relations(db: Session, project_id: int, limit: int = 40) -> list:
    """Relations the existing definition scan finds between the project's terms (one term's definition names
    another), not yet in the glossary, most confident first: [{"source", "target", "relation_type", ...}]."""
    from core.models import GlossaryRelation, GlossaryTerm
    from packages.glossary.services.usage_detection_service import scan_definitions_for_usage
    _, domains = _project_terms(db, project_id)
    if not domains:
        return []
    cands = scan_definitions_for_usage(db, tenant_id=TENANT, domains=domains)
    have = {(a, b, t) for a, b, t in db.query(GlossaryRelation.source_term_id, GlossaryRelation.target_term_id,
                                                   GlossaryRelation.relation_type).all()}
    cands = [c for c in cands if (c["source_term_id"], c["target_term_id"], c["relation_type"]) not in have]
    cands.sort(key=lambda c: -float(c.get("confidence") or 0))
    cands = cands[:limit]
    ids = {c["source_term_id"] for c in cands} | {c["target_term_id"] for c in cands}
    names = {t.id: t.term for t in db.query(GlossaryTerm).filter(GlossaryTerm.id.in_(ids)).all()} if ids else {}
    return [{"source_id": c["source_term_id"], "target_id": c["target_term_id"],
             "source": names.get(c["source_term_id"], "?"), "target": names.get(c["target_term_id"], "?"),
             "relation_type": c["relation_type"], "confidence": round(float(c.get("confidence") or 0), 2),
             "context": (c.get("match_context") or "")[:160]} for c in cands]


def accept_relation(db: Session, *, source_id: int, target_id: int, relation_type: str, user_id: int) -> bool:
    """Record a proposed relation (False when it already exists)."""
    from core.models import GlossaryRelation, GlossaryTerm
    from packages.glossary.services.history_service import create_history_entry
    src, tgt = db.get(GlossaryTerm, source_id), db.get(GlossaryTerm, target_id)
    if src is None or tgt is None or source_id == target_id:
        raise ValueError("Unknown terms.")
    if db.query(GlossaryRelation).filter_by(source_term_id=source_id, target_term_id=target_id,
                                            relation_type=relation_type).first():
        return False
    db.add(GlossaryRelation(source_term_id=source_id, target_term_id=target_id, relation_type=relation_type,
                            created_by=user_id))
    create_history_entry(db, src, "relation_added", user_id, "relation", None, f"{relation_type} -> {tgt.term}")
    db.commit()
    return True


def milestones(db: Session, project_id: int, h: Optional[dict] = None) -> list:
    """Semantic milestones — coverage, anchoring, grounding, relations and measured precision."""
    h = h or health(db, project_id)
    cal = h["calibration"]

    def m(key, value, target):
        return {"key": key, "reached": value is not None and value >= target, "value": value, "target": target}
    return [m("skos_half", h["skos_coverage"], 50), m("skos_most", h["skos_coverage"], 80),
            m("anchored", h["anchored"], 95), m("grounded", h["grounded"], 90),
            m("related", h["terms_related"], 50),
            {"key": "precision", "reached": cal["enough"] and (cal["precision"] or 0) >= 70,
             "value": cal["precision"] if cal["enough"] else None, "target": 70}]
