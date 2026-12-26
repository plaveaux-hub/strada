"""
packages/documents/services/reparse_details_service.py
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Descriptive detail of what re-parsing a document would delete, so the user can decide with the
facts in front of them rather than from counts alone.

The counts come from ``classify_service.reparse_impact`` (which follows every foreign key). This
module adds the *content*: for each affected signal, decision case, node proposal and
analyst-tagged evidence link — what it says, where it comes from, and above all whether a human
has already worked on it (arbitration, intensity, note, revisions, application to the structure,
decision validation). Items carrying human work are listed first and flagged.

Public API
----------
  reparse_details(db, doc_id, limit=200) → dict (see below)
"""
from __future__ import annotations

from typing import Optional

_EXCERPT = 180


def _short(text: Optional[str], n: int = _EXCERPT) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def _date(value) -> str:
    return value.strftime("%Y-%m-%d") if value else ""


def reparse_details(db, doc_id: int, limit: int = 200) -> dict:
    from sqlalchemy import func

    from core.models import (
        AnalysisRun, DecisionCase, DocumentPassage, EvidenceLink, NodeProposal, Signal, SignalRevision,
        SignalTension, User,
    )

    passages = db.query(DocumentPassage).filter(DocumentPassage.document_id == doc_id) \
        .order_by(DocumentPassage.page_number, DocumentPassage.paragraph_index, DocumentPassage.id).all()
    by_id = {p.id: p for p in passages}
    ids = list(by_id)
    if not ids:
        return {"passages": [], "signals": [], "decision_cases": [], "node_proposals": [], "analyst_evidence": [],
                "summary": {}, "truncated": {}}

    def where(p) -> str:
        if p is None:
            return ""
        bits = []
        if p.page_number:
            bits.append(f"p.{p.page_number}")
        if p.section_title:
            bits.append(_short(p.section_title, 60))
        return " · ".join(bits) or f"passage #{p.id}"

    users = {u.id: u.display_name for u in db.query(User)}

    # ── Signals ──────────────────────────────────────────────────────────────
    signals = db.query(Signal).filter(Signal.source_passage_id.in_(ids)).all()
    sig_ids = [s.id for s in signals]
    revisions = dict(db.query(SignalRevision.signal_id, func.count(SignalRevision.id))
                     .filter(SignalRevision.signal_id.in_(sig_ids)).group_by(SignalRevision.signal_id).all()) if sig_ids else {}
    tensions: dict = {}
    if sig_ids:
        for a, b in db.query(SignalTension.signal_a_id, SignalTension.signal_b_id).filter(
                (SignalTension.signal_a_id.in_(sig_ids)) | (SignalTension.signal_b_id.in_(sig_ids))):
            for x in (a, b):
                if x in sig_ids:
                    tensions[x] = tensions.get(x, 0) + 1
    cases_by_signal: dict = {}
    cases = db.query(DecisionCase).filter(DecisionCase.signal_id.in_(sig_ids)).all() if sig_ids else []
    for c in cases:
        cases_by_signal[c.signal_id] = cases_by_signal.get(c.signal_id, 0) + 1
    runs = {r.id: r.run_number for r in db.query(AnalysisRun).filter(
        AnalysisRun.id.in_({s.analysis_run_id for s in signals}))} if signals else {}

    sig_rows = []
    for s in signals:
        work = []
        if s.status and s.status != "proposed":
            who = f" by {s.reviewed_by}" if s.reviewed_by else ""
            when = f" on {_date(s.reviewed_at)}" if s.reviewed_at else ""
            work.append(f"{s.status}{who}{when}")
        if s.intensity:
            work.append(f"intensity: {s.intensity}")
        if s.analyst_note:
            work.append("analyst note")
        if s.final_name or s.final_desc:
            work.append("reformulated")
        if revisions.get(s.id):
            work.append(f"{revisions[s.id]} revision(s)")
        if s.created_node_id or s.applied_at:
            work.append(f"applied to the structure ({s.application_action or 'node'} #{s.created_node_id or '?'})")
        sig_rows.append({
            "id": s.id, "where": where(by_id.get(s.source_passage_id)),
            "excerpt": _short(s.raw_excerpt), "description": _short(s.description, 240),
            "dc_anchor": s.dc_anchor_id or "", "dimension": s.ppsd_dimension or "", "signal_class": s.signal_class or "",
            "direction": s.direction or "", "confidence": s.ai_confidence if s.ai_confidence is not None else "",
            "status": s.status or "proposed", "intensity": s.intensity or "",
            "run": runs.get(s.analysis_run_id, ""), "tensions": tensions.get(s.id, 0),
            "decision_cases": cases_by_signal.get(s.id, 0), "human_work": work,
            "note": _short(s.analyst_note, 200),
        })
    sig_rows.sort(key=lambda r: (not r["human_work"], r["id"]))

    # ── Decision cases ───────────────────────────────────────────────────────
    case_rows = []
    for c in cases:
        work = []
        if c.status and c.status != "draft":
            work.append(f"status: {c.status}")
        if c.hitl_validated_by:
            work.append("validated by the CDO")
        if c.downstream_action_id:
            work.append("downstream action created")
        case_rows.append({"id": c.id, "title": c.title, "status": c.status, "severity": c.severity or "",
                          "owner": users.get(c.owner_id, ""), "signal_id": c.signal_id,
                          "description": _short(c.description, 200), "human_work": work})
    case_rows.sort(key=lambda r: (not r["human_work"], r["id"]))

    # ── Node proposals ───────────────────────────────────────────────────────
    prop_rows = []
    for p in db.query(NodeProposal).filter(NodeProposal.source_passage_id.in_(ids)).all():
        work = []
        if p.status and p.status not in ("pending", "proposed"):
            work.append(f"status: {p.status}")
        if p.final_name or p.final_desc:
            work.append("reformulated")
        if p.created_node_id:
            work.append(f"applied ({p.application_action or 'node'} #{p.created_node_id})")
        prop_rows.append({"id": p.id, "where": where(by_id.get(p.source_passage_id)), "target_level": p.target_level or "",
                          "name": p.final_name or p.proposed_name or "", "status": p.status or "", "human_work": work})
    prop_rows.sort(key=lambda r: (not r["human_work"], r["id"]))

    # ── Evidence ─────────────────────────────────────────────────────────────
    ev_all = db.query(EvidenceLink).filter(EvidenceLink.passage_id.in_(ids)).all()
    analyst_ev = [e for e in ev_all if e.source != "ai_extracted"]
    ev_rows = [{"id": e.id, "where": where(by_id.get(e.passage_id)), "entity": f"{e.entity_type} {e.entity_id}",
                "note": _short(e.relevance_note, 200), "by": users.get(e.created_by, ""), "date": _date(e.created_at)}
               for e in analyst_ev]

    # ── Passages carrying dependents ─────────────────────────────────────────
    count = lambda rows, key: {r: sum(1 for x in rows if getattr(x, key) == r) for r in ids}
    n_sig = count(signals, "source_passage_id")
    n_ev_h = count(analyst_ev, "passage_id")
    n_ev_ai = count([e for e in ev_all if e.source == "ai_extracted"], "passage_id")
    pass_rows = []
    for p in passages:
        if n_sig[p.id] or n_ev_h[p.id] or n_ev_ai[p.id]:
            pass_rows.append({"id": p.id, "where": where(p), "excerpt": _short(p.content, 140), "signals": n_sig[p.id],
                              "analyst_evidence": n_ev_h[p.id], "ai_evidence": n_ev_ai[p.id]})

    summary = {
        "signals": len(sig_rows), "signals_with_human_work": sum(1 for r in sig_rows if r["human_work"]),
        "signals_applied": sum(1 for s in signals if s.created_node_id or s.applied_at),
        "decision_cases": len(case_rows), "decision_cases_with_human_work": sum(1 for r in case_rows if r["human_work"]),
        "node_proposals": len(prop_rows), "analyst_evidence": len(ev_rows),
        "ai_evidence": sum(n_ev_ai.values()),
    }
    cut = lambda rows: rows[:limit]
    truncated = {k: max(0, len(v) - limit) for k, v in (("signals", sig_rows), ("decision_cases", case_rows),
                                                         ("node_proposals", prop_rows), ("analyst_evidence", ev_rows),
                                                         ("passages", pass_rows))}
    return {"passages": cut(pass_rows), "signals": cut(sig_rows), "decision_cases": cut(case_rows),
            "node_proposals": cut(prop_rows), "analyst_evidence": cut(ev_rows), "summary": summary, "truncated": truncated}
