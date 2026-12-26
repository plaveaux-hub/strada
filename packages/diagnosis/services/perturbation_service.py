"""
perturbation_service — events that disturb the trajectory since the last stored sequence (30 Nov 2026).

"Les événements qui émaillent la vie d'une entreprise peuvent perturber une trajectoire" (author, 30 Nov 2026).
The trajectory is not a plan frozen once: the stored sequence is compared with what happened since it was computed.

Detected on the capabilities the sequence needs (required increments; critical when on the critical path):
- signal: a new degradation or risk signal from the corpus on one of these capabilities;
- level_drop / progress: the level attained now differs from the one the sequence started from;
- slip: a realization that brings one of these capabilities is late beyond its tolerance, or has an overdue
  milestone;
- new_requirement: a capability now required (a new obligation, a new BP → DC target) that the sequence does not
  contain; requirement_dropped for the reverse.

Impact: the same options are recomputed now, in memory; the targets that slip (or are newly late) are listed with
the months, and the date the required levels are reached before and after.

Nothing is changed. Re-sequencing stores a NEW sequence (the previous one is kept) and opens a What-If scenario
with one checkpoint per wave end, so the analyst compares before deciding (DOM-DL P1, P5).
"""
from __future__ import annotations

import json
from datetime import date
from typing import Optional

from sqlalchemy.orm import Session

from core.models import REEffect, REPlan, Signal
from packages.diagnosis.services import diagnosis_service as dsv
from packages.diagnosis.services import sequence_service as seq
from packages.matrices.services import re_milestone_service as ms
from packages.matrices.services import re_plan_service as rps
from core.ai_json import safe_json_field

RANK, LEVEL_OF = dsv.RANK, dsv.LEVEL_OF
BAD_SIGNAL = ("degradation",)


def _months(a: Optional[str], b: Optional[str]) -> Optional[int]:
    if not (a and b):
        return None
    return (int(b[:4]) - int(a[:4])) * 12 + int(b[5:7]) - int(a[5:7])


def _watched(waves: list, summary: dict) -> tuple:
    need, now, label = {}, {}, {}
    for w in waves:
        for i in w["increments"]:
            if i.get("required", True):
                need[i["dc"]] = max(need.get(i["dc"], 0), RANK[i["to"]])
            now.setdefault(i["dc"], i.get("attained_now"))
            label[i["dc"]] = i.get("label") or i["dc"]
    critical = {c["dc"] for c in summary.get("critical_path", [])}
    return need, now, label, critical


def _signals(db, pid, since, need, label, critical) -> list:
    out = []
    q = db.query(Signal).filter(Signal.project_id == pid, Signal.dc_anchor_id.in_(list(need)))
    if since:
        q = q.filter(Signal.created_at > since)
    for s in q.order_by(Signal.id).limit(200):
        if s.direction in BAD_SIGNAL or s.signal_class == "risk":
            out.append({"kind": "signal", "dc": s.dc_anchor_id, "label": label[s.dc_anchor_id],
                        "critical": s.dc_anchor_id in critical, "ref": s.id,
                        "what": (s.description or "")[:220]})
    return out


def _levels(F, need, now, label, critical) -> list:
    out = []
    for dc, was in now.items():
        cur = F["attained"](dc)[0]
        if was is None or cur == was:
            continue
        kind = "level_drop" if RANK[cur] < RANK[was] else "progress"
        out.append({"kind": kind, "dc": dc, "label": label[dc], "critical": dc in critical,
                    "what": f"{was} → {cur}"})
    return out


def _slips(db, pid, need, label, critical, today) -> list:
    out = []
    by_re: dict = {}
    for e in db.query(REEffect).filter(REEffect.project_id == pid, REEffect.superseded_at.is_(None),
                                        REEffect.dom_node_id.in_(list(need))):
        by_re.setdefault(e.re_node_id, set()).add(e.dom_node_id)
    if not by_re:
        return out
    plans = {p.re_node_id: p for p in db.query(REPlan).filter(REPlan.project_id == pid,
                                                              REPlan.re_node_id.in_(list(by_re)))}
    miles = ms.by_realization(db, pid, today)
    for rid, dcs in by_re.items():
        p = plans.get(rid)
        if p is None or p.lifecycle in ("cancelled", "effect_verified"):
            continue
        name = p.re_node.name if p.re_node else f"#{rid}"
        sl = rps.slippage(p)
        late_ms = [m for m in miles.get(rid, []) if m["overdue"]]
        if sl["status"] not in ("over_tolerance", "late_no_tolerance_declared") and not late_ms:
            continue
        bits = []
        if sl["status"] in ("over_tolerance", "late_no_tolerance_declared"):
            bits.append(f"{sl['days']} days late against its baseline")
        bits += [f"milestone '{m['name']}' overdue ({m['date_label']})" for m in late_ms]
        for dc in sorted(dcs):
            out.append({"kind": "slip", "dc": dc, "label": label[dc], "critical": dc in critical, "ref": rid,
                        "what": f"{name}: " + "; ".join(bits)})
    return out


def _requirements(F, need, label, critical) -> list:
    out = []
    now_req = {dc: RANK[r["level"]] for dc, r in F["required"].items()}
    stored_targets = set(need)
    for dc, lvl in now_req.items():
        if lvl > RANK[F["attained"](dc)[0]] and dc not in stored_targets:
            r = F["required"][dc]
            src = f"obligation '{r['obligation']}'" if r.get("from") == "obligation" else "the BP → DC targets"
            out.append({"kind": "new_requirement", "dc": dc, "label": dsv._label(F, dc), "critical": True,
                        "what": f"{r['level']} now required by {src}"})
    return out


def _impact(before: dict, after: dict) -> dict:
    b = {(x["dc"], x["to"]): x for x in before.get("late", [])}
    a = {(x["dc"], x["to"]): x for x in after.get("late", [])}
    targets = []
    for k, x in a.items():
        was = b.get(k, {}).get("months_late", 0)
        if x["months_late"] > was:
            targets.append({"label": x["label"], "to": x["to"], "due": x["due"], "before": was,
                            "after": x["months_late"]})
    for k, x in b.items():
        if k not in a:
            targets.append({"label": x["label"], "to": x["to"], "due": x["due"], "before": x["months_late"],
                            "after": 0})
    return {"required_end_before": before.get("required_end"), "required_end_after": after.get("required_end"),
            "delta_months": _months(before.get("required_end"), after.get("required_end")),
            "targets": sorted(targets, key=lambda t: -(t["after"] - t["before"])),
            "critical_before": [f"{c['label']} → {c['to']}" for c in before.get("critical_path", [])],
            "critical_after": [f"{c['label']} → {c['to']}" for c in after.get("critical_path", [])]}


def detect(db: Session, project_id: int, *, today: Optional[date] = None) -> dict:
    today = today or date.today()
    s = seq.latest(db, project_id)
    if s is None:
        return {"sequence_id": None, "events": [], "impact": None}
    waves = seq.waves(db, s.id)
    before = safe_json_field(s.summary, default={})
    params = safe_json_field(s.params, default={})
    need, now, label, critical = _watched(waves, before)
    F = dsv._facts(db, project_id, today)
    events = (_requirements(F, need, label, critical) + _levels(F, need, now, label, critical)
              + _slips(db, project_id, need, label, critical, today)
              + _signals(db, project_id, s.created_at, need, label, critical))
    order = {"new_requirement": 0, "level_drop": 1, "slip": 2, "signal": 3, "progress": 4}
    events.sort(key=lambda e: (not e["critical"], order[e["kind"]], e["label"]))
    after = seq.compute(db, project_id, capacity=params.get("capacity"), options=params.get("options"),
                        today=today)["summary"]
    return {"sequence_id": s.id, "since": s.created_at.isoformat()[:16].replace("T", " ") if s.created_at else None,
            "events": events, "disturbing": sum(1 for e in events if e["kind"] != "progress"),
            "impact": _impact(before, after)}


def resequence(db: Session, project_id: int, *, user_id=None, today: Optional[date] = None) -> dict:
    """Store a new sequence with the same options and open a What-If scenario to compare. Nothing is approved."""
    from packages.whatif.services import scenario_service as wsv
    found = detect(db, project_id, today=today)
    old = seq.latest(db, project_id)
    if old is None:
        raise ValueError("Compute a sequence first.")
    params = safe_json_field(old.params, default={})
    new = seq.sequence(db, project_id, capacity=params.get("capacity"), options=params.get("options"),
                       user_id=user_id, today=today)
    checkpoints = [w["end"] for w in seq.waves(db, new.id) if w.get("end")]
    kinds = sorted({e["kind"].replace("_", " ") for e in found["events"]})
    sc = wsv.create(db, project_id, name=f"Re-sequencing — sequence #{new.id} (after #{old.id})",
                    purpose=(f"Trajectory recomputed after {found['disturbing']} disturbing event(s)"
                             + (f" ({', '.join(kinds)})" if kinds else "")
                             + f". Previous sequence #{old.id} is kept for comparison. Nothing is approved."),
                    checkpoints=checkpoints, user_id=user_id)
    summary = safe_json_field(new.summary, default={})
    summary["resequenced_from"] = {"sequence_id": old.id, "events": len(found["events"]), "whatif_scenario": sc.id}
    new.summary = json.dumps(summary)
    db.commit()
    return {"sequence": new, "previous": old.id, "whatif_scenario": sc.id, "impact": found["impact"]}
