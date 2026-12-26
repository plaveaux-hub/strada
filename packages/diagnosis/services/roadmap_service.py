"""
roadmap_service — X-6: a roadmap proposal from a sequence (SPEC §9).

Each increment of each wave becomes a *proposed* realization in the existing realization plan:
  - one realization per capability and wave, lifecycle `proposed`, subtype `dc_initiative`;
  - one RE effect per increment and dimension: one level, not the whole way to the required profile;
  - a forecast window from the wave order: wave n runs from start + (n − 1) × wave length to the end of
    that span (month grain); the effect date is the end of the window.

Overlap, not handover: an increment of a target sits in the wave after the increment that brings its
enabler to the start threshold, so the target's forecast start is the date of that effect, never the end
of the enabler's later increments. Rule D-08 therefore finds nothing on a generated proposal.

Budget and dates stay indicative; the analyst completes them and approval follows the existing lifecycle.
The proposal is then opened in What-If as a scenario, with one checkpoint per wave end, so the CDO can
compare orderings before approving anything. Nothing is approved here.
"""
from __future__ import annotations

import calendar
import json
from datetime import date
from typing import Optional

from sqlalchemy.orm import Session

from core.models import DCRELink, DiagSequence, ProjectEdge, ProjectNode, REEffect
from packages.diagnosis.services import sequence_service as seq
from core.ai_json import safe_json_field


def _add_months(d: date, months: int) -> date:
    m = d.month - 1 + months
    return date(d.year + m // 12, m % 12 + 1, 1)


def _label(d: date) -> str:
    return f"{d.year:04d}-{d.month:02d}"


def _month_end(d: date) -> date:
    return date(d.year, d.month, calendar.monthrange(d.year, d.month)[1])


def windows(n_waves: int, start: date, wave_months: int) -> list:
    """[(start label, end label, effect date)] per wave, at month grain."""
    out = []
    for i in range(n_waves):
        s = _add_months(date(start.year, start.month, 1), i * wave_months)
        e = _add_months(s, wave_months - 1)
        out.append((_label(s), _label(e), _month_end(e)))
    return out


def _own_window(incs: list, summary: dict, start: date, default: tuple) -> tuple:
    """The increments' own months when the sequence has them (estimated durations, 30 Nov 2026), shifted to the
    start chosen for the proposal; else the wave window."""
    if not all(i.get("start") and i.get("end") for i in incs) or not summary.get("start"):
        return default
    base = date(int(summary["start"][:4]), int(summary["start"][5:7]), 1)
    shift = (start.year - base.year) * 12 + start.month - base.month

    def mv(lbl):
        return _add_months(date(int(lbl[:4]), int(lbl[5:7]), 1), shift)
    s = min(mv(i["start"]) for i in incs)
    e = max(mv(i["end"]) for i in incs)
    return _label(s), _label(e), _month_end(e)


def propose(db: Session, project_id: int, sequence_id: int, *, start: Optional[date] = None,
            wave_months: int = 3, user_id=None, whatif: bool = True) -> dict:
    from packages.matrices.services import re_plan_service as rps
    s = db.get(DiagSequence, sequence_id)
    if s is None or s.project_id != project_id:
        raise LookupError("Sequence not found")
    summary = safe_json_field(s.summary, default={})
    if summary.get("proposal"):
        raise ValueError("This sequence already has a roadmap proposal. Compute a new sequence to propose again.")
    if not 1 <= int(wave_months) <= 24:
        raise ValueError("A wave lasts between 1 and 24 months.")
    start = start or _add_months(date.today(), 1)
    ws = seq.waves(db, s.id)
    if not ws:
        raise ValueError("The sequence has no increment: nothing to propose.")
    win = windows(len(ws), start, int(wave_months))
    created = []
    for w in ws:
        s_lbl, e_lbl, eff_date = win[w["number"] - 1]
        by_dc: dict = {}
        for inc in w["increments"]:
            by_dc.setdefault(inc["dc"], []).append(inc)
        for dc, incs in by_dc.items():
            top = incs[-1]
            s_lbl, e_lbl, eff_date = _own_window(incs, summary, start, win[w["number"] - 1])
            node = ProjectNode(project_id=project_id, level="realization", node_subtype="dc_initiative",
                               name=f"{top['label']} → {top['to'].replace('_', ' ')} (wave {w['number']})"[:500],
                               description=" ".join(i["reason"] for i in incs)[:4000], status="draft")
            db.add(node)
            db.flush()
            rps.upsert_plan(db, project_id=project_id, re_node_id=node.id, user_id=user_id, grain="month",
                            start=s_lbl, end=e_lbl, source="analyst",
                            reason=f"Diagnosis roadmap proposal, sequence #{s.id}, wave {w['number']}")
            for inc in incs:
                for dim in inc["dimensions"]:
                    db.add(REEffect(project_id=project_id, re_node_id=node.id, dom_node_id=dc, dimension=dim,
                                    from_level=inc["from"], to_level=inc["to"], effect_label=e_lbl,
                                    effect_date=eff_date, source="analyst",
                                    reason=f"Increment of sequence #{s.id}"[:300], created_by=user_id))
            db.add(DCRELink(project_id=project_id, dc_node_id=dc, re_node_id=node.id,
                            dc_action="creation" if incs[0]["from"] == "absent" else "evolution",
                            ownership="data_office", created_by=user_id))
            db.add(ProjectEdge(project_id=project_id, source_type="dom_node", source_id=dc,
                               target_type="project_node", target_id=str(node.id), matrix_type="IDF",
                               impact="highly_significant", created_by=user_id))
            created.append(node.id)
    scenario_id = None
    if whatif:
        from packages.whatif.services import scenario_service as wsv
        sc = wsv.create(db, project_id, name=f"Diagnosis roadmap — sequence #{s.id}",
                        purpose=(f"Proposed realizations of sequence #{s.id} ({len(ws)} waves of {wave_months} "
                                 "months). Duplicate this scenario to compare other orderings before approving."),
                        checkpoints=[e for _s, e, _d in win], user_id=user_id)
        scenario_id = sc.id
    summary["proposal"] = {"realizations": created, "start": _label(start), "wave_months": int(wave_months),
                           "whatif_scenario": scenario_id}
    s.summary = json.dumps(summary)
    db.commit()
    return summary["proposal"]
