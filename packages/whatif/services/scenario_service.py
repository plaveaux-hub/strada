"""
packages/whatif/services/scenario_service.py — scenarios, natives, project prerequisites, promotion.

A scenario stores only its checkpoints and mutations; it is recomputed on today's picture every time
(decided 17 November 2026, Q5). It never writes to live data. Promoted, it becomes an option of a
decision case that points back to it (the option stays recomputable).
"""
from __future__ import annotations
from core.timeutil import utcnow

import json
from typing import Optional

from sqlalchemy.orm import Session

from core import temporal
from packages.whatif.services import simulation_service as sim
from packages.whatif.services.state_service import build_snapshot, checkpoints_from
from core.ai_json import safe_json_field

PPSD = ("people", "process", "system", "data")
LEVELS = ("absent", "basic", "on_par", "leading")


# ── scenarios ────────────────────────────────────────────────────────────────

def mutations_of(sc) -> list:
    try:
        v = safe_json_field(sc.mutations, default=[])
        return v if isinstance(v, list) else []
    except ValueError:
        return []


def checkpoints_of(sc) -> list:
    try:
        return checkpoints_from(safe_json_field(sc.checkpoints, default=[]))
    except ValueError:
        return []


def get(db: Session, project_id: int, scenario_id: int):
    from core.models import WhatIfScenario
    return (db.query(WhatIfScenario)
            .filter(WhatIfScenario.id == scenario_id, WhatIfScenario.project_id == project_id).first())


def list_scenarios(db: Session, project_id: int, include_archived: bool = False) -> list:
    from core.models import WhatIfScenario
    q = db.query(WhatIfScenario).filter(WhatIfScenario.project_id == project_id)
    if not include_archived:
        q = q.filter(WhatIfScenario.status != "archived")
    return q.order_by(WhatIfScenario.updated_at.desc()).all()


def create(db: Session, project_id: int, *, name: str, purpose: Optional[str], checkpoints: list,
           user_id: Optional[int]) :
    from core.models import WhatIfScenario
    name = (name or "").strip()
    if not name:
        raise ValueError("Give the scenario a name.")
    cps = checkpoints_from(checkpoints)
    if not cps:
        raise ValueError("Give at least one checkpoint date (YYYY, YYYY-QN, YYYY-HN, YYYY-MM or YYYY-MM-DD).")
    sc = WhatIfScenario(project_id=project_id, name=name[:200], purpose=(purpose or "").strip() or None,
                        checkpoints=json.dumps(cps), mutations="[]", status="draft", created_by=user_id)
    db.add(sc)
    db.flush()
    return sc


def update_meta(sc, *, name: Optional[str] = None, purpose: Optional[str] = None,
                checkpoints: Optional[list] = None, status: Optional[str] = None) -> None:
    from core.models import SCENARIO_STATUSES
    if name is not None:
        if not name.strip():
            raise ValueError("Give the scenario a name.")
        sc.name = name.strip()[:200]
    if purpose is not None:
        sc.purpose = purpose.strip() or None
    if checkpoints is not None:
        cps = checkpoints_from(checkpoints)
        if not cps:
            raise ValueError("Give at least one checkpoint date.")
        sc.checkpoints = json.dumps(cps)
    if status is not None:
        if status not in SCENARIO_STATUSES or status == "promoted":
            raise ValueError("Unknown status.")
        sc.status = status


def add_mutation(sc, mutation: dict) -> None:
    if mutation.get("type") not in sim.MUTATION_TYPES:
        raise ValueError("Unknown change.")
    if not (mutation.get("why") or "").strip():
        raise ValueError("Say why (every change of a scenario carries its reason).")
    muts = mutations_of(sc)
    muts.append(mutation)
    sc.mutations = json.dumps(muts)


def remove_mutation(sc, index: int) -> None:
    muts = mutations_of(sc)
    if not 0 <= index < len(muts):
        raise ValueError("No such change.")
    muts.pop(index)
    sc.mutations = json.dumps(muts)


def duplicate(db: Session, sc, user_id: Optional[int]):
    from core.models import WhatIfScenario
    copy_ = WhatIfScenario(project_id=sc.project_id, name=f"{sc.name} (copy)"[:200], purpose=sc.purpose,
                           checkpoints=sc.checkpoints, mutations=sc.mutations, status="draft", created_by=user_id)
    db.add(copy_)
    db.flush()
    return copy_


def compute(db: Session, sc, snapshot: Optional[dict] = None) -> dict:
    """Recompute the scenario on today's picture (Q5)."""
    snap = snapshot if snapshot is not None else build_snapshot(db, sc.project_id)
    result = sim.run(snap, mutations_of(sc), checkpoints_of(sc))
    sc.last_computed_at = utcnow()
    result["snapshot_today"] = snap["today"]
    return result


def compare(db: Session, scenarios: list) -> dict:
    snap = build_snapshot(db, scenarios[0].project_id) if scenarios else None
    results = {sc.id: compute(db, sc, snap) for sc in scenarios}
    return {"results": results, **sim.compare(results)}


def describe(mutation: dict, labels: dict) -> str:
    """One readable line for a change, used in lists and in promoted options."""
    t = mutation.get("type")
    n = lambda k: labels.get(mutation.get(k), mutation.get(k))  # noqa: E731
    lv = lambda v: (v or "—").replace("_", " ")  # noqa: E731
    if t == "set_level":
        when = f" from {mutation['date']}" if mutation.get("date") else " now"
        return f"Assume {n('node')} is {lv(mutation.get('level'))} on {mutation.get('dimension')}{when}"
    if t == "set_target":
        return f"Target of {n('node')} on {mutation.get('dimension')}: {lv(mutation.get('level'))}"
    if t == "shift_re":
        m = int(mutation.get("months") or 0)
        return f"Shift {n('re')} by {m:+d} month(s)"
    if t == "set_re":
        parts = [f"{k.replace('_', ' ')} {mutation[k]}" for k in
                 ("lifecycle", "build_budget", "running_cost", "start", "end") if mutation.get(k) is not None]
        return f"Change {n('re')}: " + ", ".join(parts)
    if t == "cancel_re":
        return f"Cancel {n('re')}"
    if t == "add_re":
        return f"New realization '{mutation.get('name')}' ({mutation.get('start') or '?'} → {mutation.get('end') or '?'})"
    if t == "add_effect":
        return f"{n('re')} delivers {lv(mutation.get('to_level'))} on {n('node')} / {mutation.get('dimension')}"
    if t == "set_effect":
        return f"Effect {mutation.get('effect')}: " + ", ".join(
            x for x in (lv(mutation.get('to_level')) if mutation.get('to_level') else "", mutation.get("date") or "") if x)
    if t == "remove_effect":
        return f"Remove effect {mutation.get('effect')}"
    if t == "set_share":
        sh = mutation.get("share")
        return f"Share of {n('re')} for {n('node')}: " + (f"{sh}%" if sh is not None else "equal split")
    if t == "add_prereq":
        return (f"{n('target')} needs {n('source')} at {lv(mutation.get('min_level'))} "
                f"({mutation.get('dimension', 'all')})")
    if t == "remove_prereq":
        return f"Lift the prerequisite {n('source')} → {n('target')} ({mutation.get('dimension', 'all')})"
    if t == "accept_risk":
        return f"Use {n('node')} below its expected readiness, risk accepted until {mutation.get('until')}"
    return t or "?"


def promote(db: Session, sc, *, case_id: int, user_id: Optional[int], labels: dict):
    """Turn the scenario into an option of a decision case. The option describes the changes and
    links to the scenario; nothing else is written (DOM-DL P1)."""
    from core.models import DecisionCase, DecisionOption
    case = db.query(DecisionCase).filter(DecisionCase.id == case_id,
                                         DecisionCase.project_id == sc.project_id).first()
    if case is None:
        raise ValueError("Decision case not found.")
    if case.status in ("closed", "abandoned"):
        raise ValueError("This decision case is closed.")
    result = compute(db, sc)
    muts = mutations_of(sc)
    lines = [f"- {describe(m, labels)} — {m.get('why', '')}" for m in muts]
    last = result["checkpoints"][-1] if result["checkpoints"] else None
    summary = (f"At {last['label']}: {last['met']}/{last['total']} targets met"
               f"{'; every target at stake met' if result['sufficient'] else ''}." if last else "")
    opt = DecisionOption(
        case_id=case.id, title=f"What-If: {sc.name}"[:300], variant="medium", status="draft",
        description="\n".join([sc.purpose or "", summary, "", "Changes:", *lines]).strip(),
        hypotheses=json.dumps([m.get("why", "") for m in muts if m.get("type") in sim.REVERSIBLE]),
        dependencies=json.dumps([{"type": "whatif_scenario", "id": sc.id, "label": sc.name}]),
        reversibility_score=result["reversibility"], auto_generated=False, created_by=user_id,
        analyst_note=f"Promoted from What-If scenario #{sc.id}; its results are recomputed on today's picture.")
    db.add(opt)
    db.flush()
    sc.status, sc.promoted_case_id, sc.promoted_option_id = "promoted", case.id, opt.id
    return opt


# ── natives ──────────────────────────────────────────────────────────────────

def save_native(db: Session, project_id: int, *, native_id: Optional[int], name: str,
                description: Optional[str], owner_ou_id: Optional[int], user_id: Optional[int]):
    from core.models import DCNative
    name = (name or "").strip()
    if not name:
        raise ValueError("Give the capability its name, as the organisation says it.")
    dup = db.query(DCNative).filter(DCNative.project_id == project_id, DCNative.name == name,
                                    DCNative.id != (native_id or -1)).first()
    if dup:
        raise ValueError("A native capability with that name already exists.")
    if native_id:
        n = db.query(DCNative).filter(DCNative.id == native_id, DCNative.project_id == project_id).first()
        if n is None:
            raise ValueError("Native capability not found.")
        old = n.name
        n.name = name
        if old != name:
            from core.models import DCMapping
            for m in db.query(DCMapping).filter(DCMapping.native_id == n.id).all():
                m.ou_name = name
    else:
        n = DCNative(project_id=project_id, name=name, created_by=user_id)
        db.add(n)
    n.description = (description or "").strip() or None
    n.owner_ou_id = owner_ou_id or None
    db.flush()
    return n


def set_native_levels(db: Session, native, levels: dict, user_id: Optional[int]) -> None:
    """levels: {dim: {"current", "current_note", "target", "target_note"}}; empty values clear.

    Since m121 a native's levels are DC state rows of the native (current level and commitment level, with their
    history), written through the same service as an anchor's — the target is the native's commitment level."""
    from packages.dc_dashboard.services.state_service import set_ppsd_level
    for dim, v in levels.items():
        if dim not in PPSD:
            continue
        cur, tgt = v.get("current") or None, v.get("target") or None
        if (cur and cur not in LEVELS) or (tgt and tgt not in LEVELS):
            raise ValueError("Levels are absent, basic, on_par or leading.")
        for which, level, note in (("current", cur, v.get("current_note")), ("target", tgt, v.get("target_note"))):
            set_ppsd_level(db, project_id=native.project_id, dc_anchor_id=None, native_id=native.id, ppsd_sub=dim,
                           which=which, level=level, note=(note or "").strip(), changed_by="whatif",
                           user_id=user_id)


def map_native(db: Session, project_id: int, native, *, dc_id: str, coverage: Optional[str] = None,
               components=None, perimeter: Optional[str] = None) -> None:
    """Map a native to an anchor. ``components`` (PPSD names) gives the coverage share — 25 % per covered component
    — and derives ``coverage`` (m121); without it, the legacy ``coverage`` full / partial is recorded."""
    from core.models import DCMapping, DOMNode
    from packages.dc_dashboard.services.native_service import set_coverage
    if db.get(DOMNode, dc_id) is None:
        raise ValueError("Unknown DC anchor.")
    if components is None and coverage not in ("full", "partial"):
        raise ValueError("Coverage is full or partial.")
    row = db.query(DCMapping).filter(DCMapping.project_id == project_id, DCMapping.native_id == native.id,
                                     DCMapping.dom_dc_id == dc_id).first()
    if row is None:
        row = DCMapping(project_id=project_id, native_id=native.id, ou_name=native.name, dom_dc_id=dc_id,
                        source="manual", status="validated")
        db.add(row)
    if components is not None:
        set_coverage(row, components, perimeter)
    else:
        row.coverage = coverage


def unmap_native(db: Session, project_id: int, native, dc_id: str) -> None:
    from core.models import DCMapping
    for row in db.query(DCMapping).filter(DCMapping.project_id == project_id, DCMapping.native_id == native.id,
                                          DCMapping.dom_dc_id == dc_id).all():
        db.delete(row)


def delete_native(db: Session, project_id: int, native) -> None:
    from core.models import DCMapping, DCNativeLevel, DCPrerequisite, DCRELink, DCStateIndicator
    key = f"n:{native.id}"
    db.query(DCNativeLevel).filter(DCNativeLevel.native_id == native.id).delete()      # legacy rows (before m121)
    db.query(DCStateIndicator).filter(DCStateIndicator.native_id == native.id).delete(synchronize_session=False)
    db.query(DCRELink).filter(DCRELink.native_id == native.id).delete(synchronize_session=False)
    for m in db.query(DCMapping).filter(DCMapping.native_id == native.id).all():
        m.native_id = None
    db.query(DCPrerequisite).filter(DCPrerequisite.project_id == project_id,
                                    (DCPrerequisite.source == key) | (DCPrerequisite.target == key)).delete(
        synchronize_session=False)
    from core.cascade import delete_object
    delete_object(db, native)


# ── project prerequisites ────────────────────────────────────────────────────

def save_prerequisite(db: Session, project_id: int, *, source: str, target: str, dimension: str,
                      min_level: Optional[str], action: str, why: str, user_id: Optional[int], nodes: dict):
    from core.models import DCPrerequisite, PREREQ_ACTIONS, PREREQ_DIMENSIONS, PREREQ_MIN_LEVELS
    if source not in nodes or target not in nodes or source == target:
        raise ValueError("Choose two different capabilities of the project.")
    if dimension not in PREREQ_DIMENSIONS or action not in PREREQ_ACTIONS:
        raise ValueError("Unknown dimension or action.")
    if action != "waive" and min_level not in PREREQ_MIN_LEVELS:
        raise ValueError("Give the minimum level the source must hold.")
    if not (why or "").strip():
        raise ValueError("Say why: the Data Office's choice must stay readable.")
    row = db.query(DCPrerequisite).filter(DCPrerequisite.project_id == project_id, DCPrerequisite.source == source,
                                          DCPrerequisite.target == target, DCPrerequisite.dimension == dimension).first()
    if row is None:
        row = DCPrerequisite(project_id=project_id, source=source, target=target, dimension=dimension,
                             created_by=user_id)
        db.add(row)
    row.action, row.min_level, row.why = action, (None if action == "waive" else min_level), why.strip()
    db.flush()
    return row


def checkpoint_label(cp: str) -> str:
    return temporal.label(cp, cp)
