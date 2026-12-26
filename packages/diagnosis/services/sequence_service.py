"""
sequence_service — X-4: start thresholds, increments, staircase sequencing, critical path (SPEC §6.3, §7).

No tunnel effect. The unit of sequencing is an increment: one capability moving up one level
(absent → basic → on par → leading). An enabler does not have to be complete before the capability it
enables can start: it only has to reach the level that is necessary and sufficient for the next increment
of that capability (the start threshold), then it goes on progressing. Read per increment, the default
threshold keeps the enabler one step ahead and never at the same level: an increment to Basic waits only for
project refinements (SPEC §17, confirmed by the author on 30 Nov 2026).

Necessary and sufficient (author, 30 Nov 2026: "on ne peut pas faire bouillir l'océan"):
- **required** increments lead to a required level (BP → DC targets, obligations) through relations that
  gate a start;
- **deferrable** increments only serve the scope the selected patterns add (extensions, built to Basic by
  default) — they come after the required ones;
- relations that do not gate a start are kept visible on the increment: contributions between the watch
  percentage and the threshold ("to watch"), and `feeds` unless the project makes them blocking (option, or a
  refinement with a readiness condition).

Critical path and agenda: every increment lasts one wave (``wave_months``, 3 by default); the forward pass is
the layering, the backward pass gives the latest wave and the slack; increments without slack form the critical
path. A target with an obligation due date gets its deadline wave; a later wave is reported as late.

Constraints within a wave, recorded on it: obligation due dates, risk score from the register, optional capacity
cap. Reversibility is not recorded per capability in STRADA: listed as not applied.

The AI plays no part. Nothing here writes a level, a plan or a risk; the human arbitrates (DOM-DL P1).
"""
from __future__ import annotations

import json
from datetime import date
from typing import Optional

import networkx as nx
from sqlalchemy.orm import Session

from core.models import DiagRisk, DiagSequence, DiagWave
from packages.diagnosis.services import diagnosis_service as dsv
from packages.readiness.services import relations_service as rel
from core.ai_json import safe_json_field

RANK, LEVEL_OF = dsv.RANK, dsv.LEVEL_OF
DEFAULT_OPTIONS = {"feeds_blocking": False, "watch_from_pct": 50, "extensions": True,
                   "extension_level": "basic", "wave_months": 3}
OPTION_BOUNDS = {"watch_from_pct": (1, 100), "wave_months": (1, 24)}


def clean_options(raw: Optional[dict]) -> dict:
    o = dict(DEFAULT_OPTIONS)
    for k, v in (raw or {}).items():
        if k not in DEFAULT_OPTIONS or v is None or v == "":
            continue
        if isinstance(DEFAULT_OPTIONS[k], bool):
            o[k] = v in (True, "1", "true", "on", 1)
        elif k == "extension_level":
            if v not in ("basic", "on_par", "leading"):
                raise ValueError("The extension level is basic, on par or leading.")
            o[k] = v
        else:
            v = int(v)
            lo, hi = OPTION_BOUNDS[k]
            if not lo <= v <= hi:
                raise ValueError(f"{k} must be between {lo} and {hi}.")
            o[k] = v
    return o


# ── relations: which ones gate a start ─────────────────────────────────────────

def relations(db: Session, project_id: int, F: dict, params: dict, options: dict) -> tuple:
    """(gating, soft): target -> [(enabler, kind, pct, row, origin)] / target -> [{enabler, kind, pct, why}]."""
    gating: dict = {}
    soft: dict = {}
    for c in F["contrib"]:
        if c["source"] == c["target"]:
            continue
        w = c["weight"] or 0
        if w >= params["threshold_pct"]:
            gating.setdefault(c["target"], []).append((c["source"], "contribution", w, c, c.get("origin")))
        elif w >= options["watch_from_pct"]:
            soft.setdefault(c["target"], []).append({"enabler": c["source"], "kind": "watch", "pct": w,
                                                     "why": f"contribution {w} % (below the {params['threshold_pct']} % threshold)"})
    for r in rel.effective(db, project_id):
        for up, down in rel.reliance(r):
            if up == down:
                continue
            explicit = bool(r.get("min_source_level"))
            if r["layer"] == "flow" and not (options["feeds_blocking"] or explicit):
                soft.setdefault(down, []).append({"enabler": up, "kind": "flow", "pct": None,
                                                  "why": "feeds (data flow): informs, does not hold the start"})
                continue
            gating.setdefault(down, []).append((up, r["layer"], 100, r, r.get("origin")))
    # the analyst may make necessary a condition the engine does not gate (a flow, a weak contribution)
    for (e, t, _lvl), a in (F.get("arbitrations") or {}).items():
        if a["min_level"] and not any(g[0] == e for g in gating.get(t, [])):
            gating.setdefault(t, []).append((e, "arbitration", None, {"source": e, "target": t}, "analyst"))
    return gating, soft


def _threshold(level_rank: int, kind: str, pct: float, row: dict, full_rule_pct: int, arb=None) -> tuple:
    """Level an enabler must hold before the increment to level_rank starts.

    A project refinement applies as recorded. The default rule is read per increment: the enabler stays one
    step ahead, never at the same level, so the default threshold is capped one level below the increment."""
    lvl, basis = dsv.start_threshold(LEVEL_OF[level_rank], pct or 100, row, full_rule_pct, arb)
    if kind == "arbitration" and basis != dsv.ARBITRATED:
        return 0, "not arbitrated for this step"          # made necessary for another step only
    if kind != "contribution" and basis.startswith("default rule: contribution"):
        basis = "default rule"
    th = RANK[lvl]
    if basis not in ("project refinement", dsv.ARBITRATED):
        th = min(th, level_rank - 1)
    return th, basis


def _close(seed: dict, gating: dict, cur, params: dict, why: dict, arb=None) -> dict:
    """Fixed point of the levels needed from `seed` through the gating relations."""
    needed = dict(seed)
    changed = True
    while changed:
        changed = False
        for t, top in list(needed.items()):
            for L in range(cur(t) + 1, top + 1):
                for e, kind, pct, row, origin in gating.get(t, []):
                    th, basis = _threshold(L, kind, pct, row, params["full_rule_pct"], arb)
                    if th > cur(e) and th > needed.get(e, 0):
                        needed[e] = th
                        changed = True
                    if th > cur(e):
                        w = {"kind": "enabler", "for": t, "for_level": LEVEL_OF[L], "threshold": LEVEL_OF[th],
                             "basis": basis, "relation": kind, "contribution_pct": pct, "origin": origin}
                        if w not in why.setdefault(e, []):
                            why[e].append(w)
    return needed


def plan_increments(db: Session, project_id: int, F: dict, params: dict, options: Optional[dict] = None) -> dict:
    """Needed levels (required, then with extensions), increments and their dependencies."""
    options = options or dict(DEFAULT_OPTIONS)
    gating, soft = relations(db, project_id, F, params, options)
    current: dict = {}

    def cur(dc):
        if dc not in current:
            current[dc] = RANK[F["attained"](dc)[0]]
        return current[dc]

    why: dict = {}
    seed = {}
    for dc, rq in F["required"].items():
        if RANK[rq["level"]] > cur(dc):
            seed[dc] = RANK[rq["level"]]
            why.setdefault(dc, []).append({"kind": "target", "level": rq["level"], "from": rq["from"],
                                           "obligation": rq.get("obligation")})
    arb = F.get("arbitrations")
    required = _close(seed, gating, cur, params, why, arb)
    needed = dict(required)
    extensions = set()
    if options["extensions"]:
        ext_seed = dict(required)
        lvl = RANK[options["extension_level"]]
        for dc in F.get("scope") or ():
            if dc not in F["required"] and lvl > cur(dc) and lvl > ext_seed.get(dc, 0):
                ext_seed[dc] = lvl
                extensions.add(dc)
                why.setdefault(dc, []).append({"kind": "extension", "level": options["extension_level"]})
        needed = _close(ext_seed, gating, cur, params, why, arb)
    g = nx.DiGraph()
    for dc, top in needed.items():
        for L in range(cur(dc) + 1, top + 1):
            g.add_node((dc, L), required=L <= required.get(dc, 0))
            if L - 1 > cur(dc):
                g.add_edge((dc, L - 1), (dc, L))
            for e, kind, pct, row, origin in gating.get(dc, []):
                th, basis = _threshold(L, kind, pct, row, params["full_rule_pct"], arb)
                if th > cur(e):
                    g.add_edge((e, th), (dc, L), kind=kind, origin=origin, basis=basis, enabler=e)
                a = (arb or {}).get((e, dc, LEVEL_OF[L]))
                if a is not None:
                    g.nodes[(dc, L)].setdefault("arbitrated", []).append(e)
                    if a.get("perimeter"):
                        g.nodes[(dc, L)].setdefault("perimeters", []).append(
                            {"enabler": e, "label": dsv._label(F, e), "level": a["min_level"],
                             "perimeter": a["perimeter"]})
    return {"graph": g, "current": current, "needed": needed, "required": required, "why": why,
            "soft": soft, "extensions": extensions}


# ── layering, critical path ───────────────────────────────────────────────────

def _due(F: dict, dc: str):
    due = None
    for _p, o in F["obligations"]:
        if o.due_date and dc in set(dsv.intake.obligation_anchors(o)):
            due = o.due_date if due is None else min(due, o.due_date)
    return due


def _priority(F: dict, risks: dict, dc: str, L: Optional[int] = None) -> tuple:
    """Due date first, then risk, then the more reversible (DOM-DL P5) when estimated, then the id."""
    hard = 0
    if L is not None:
        hard = 1 if (F.get("estimates") or {}).get((dc, LEVEL_OF[L]), {}).get("reversibility") == "hard" else 0
    return (_due(F, dc) or date.max, -risks.get(dc, 0), hard, dc)


def _risk_scores(db: Session, project_id: int) -> dict:
    risks: dict = {}
    for r in db.query(DiagRisk).filter(DiagRisk.project_id == project_id, DiagRisk.status == "open"):
        score = (r.probability_override or r.probability) * (r.impact_override or r.impact)
        if r.dc_anchor_id:
            risks[r.dc_anchor_id] = max(risks.get(r.dc_anchor_id, 0), score)
    return risks


def _layer(cond, members: dict, F: dict, risks: dict, capacity: Optional[int], units=None, first_wave=1,
           placed=None) -> list:
    """[(wave number, units, notes)] — each unit in the first wave after the units it waits for."""
    remaining = set(units if units is not None else cond.nodes)
    placed = placed if placed is not None else {}
    out: list = []
    number = first_wave - 1
    while remaining:
        number += 1
        ready = [u for u in remaining
                 if all(placed.get(p) is not None and placed[p] < number for p in cond.predecessors(u))]
        if not ready:                               # waits only for units of the current wave: next wave
            if not any(all(placed.get(p) is not None for p in cond.predecessors(u)) for u in remaining):
                raise RuntimeError("sequencing: a unit waits for an unplaced unit")
            out.append((number, [], []))
            continue
        ready.sort(key=lambda u: min(_priority(F, risks, dc, L) for dc, L in members[u]))
        wave, size, deferred, notes = [], 0, [], []
        for u in ready:
            n = len(members[u])
            if capacity and size and size + n > capacity:
                deferred.append(u)
                continue
            wave.append(u)
            size += n
        if capacity and size > capacity:
            notes.append(f"A group built together has {size} increments, above the capacity of {capacity}: "
                          "kept in one wave.")
        if deferred:
            notes.append(f"Capacity {capacity} per wave: {sum(len(members[u]) for u in deferred)} ready "
                         "increment(s) moved to a later wave, the latest due dates and lowest risks first.")
        for u in wave:
            placed[u] = number
            remaining.discard(u)
        out.append((number, wave, notes))
    return [w for w in out if w[1] or w[2]]


def _add_months(d: date, months: int) -> date:
    m = d.month - 1 + months
    return date(d.year + m // 12, m % 12 + 1, 1)


def _months_between(a: date, b: date) -> int:
    return (b.year - a.year) * 12 + b.month - a.month


def _duration(F: dict, unit_members: list, wave_months: int) -> int:
    est = F.get("estimates") or {}
    return max((est.get((dc, LEVEL_OF[L]), {}).get("months") or wave_months) for dc, L in unit_members)


def _forward(cond, members: dict, placed: dict, F: dict, wave_months: int) -> tuple:
    """Earliest start and finish in months; a unit moved by the capacity starts when a slot of the previous wave frees."""
    dur = {u: _duration(F, members[u], wave_months) for u in cond.nodes}
    es, ef, by_wave = {}, {}, {}
    for u in sorted(cond.nodes, key=lambda x: placed[x]):
        by_wave.setdefault(placed[u], []).append(u)
    for w in sorted(by_wave):
        for u in by_wave[w]:
            preds = list(cond.predecessors(u))
            t = max([ef[p] for p in preds] + [0])
            prev = by_wave.get(w - 1)
            if prev and w > max([placed[p] for p in preds] + [0]) + 1:
                t = max(t, min(ef[p] for p in prev))
            es[u], ef[u] = t, t + dur[u]
    return es, ef, dur


def _chain(cond, members: dict, critical: set, es: dict, ef: dict, end: int) -> list:
    chain = []
    last = [u for u in critical if ef[u] == end]
    u = min(last, key=lambda x: members[x]) if last else None
    while u is not None:
        chain.append(u)
        preds = [p for p in cond.predecessors(u) if p in critical and ef[p] == es[u]]
        u = min(preds, key=lambda x: members[x]) if preds else None
    chain.reverse()
    return chain


def _late(members: dict, req_units: set, placed: dict, ef: dict, F: dict, start: date) -> list:
    late = []
    for u in req_units:
        for dc, L in members[u]:
            rq = F["required"].get(dc)
            due = _due(F, dc) if rq and L <= RANK[rq["level"]] else None
            if not due:
                continue
            deadline = _months_between(start, due) + 1           # within the due month
            if ef[u] > deadline:
                late.append({"dc": dc, "label": dsv._label(F, dc), "to": LEVEL_OF[L], "due": due.isoformat(),
                             "wave": placed[u], "end": _add_months(start, ef[u] - 1).isoformat()[:7],
                             "months_late": ef[u] - deadline})
    return sorted(late, key=lambda x: -x["months_late"])


def critical_path(cond, members: dict, placed: dict, req_units: set, F: dict, start: date, wave_months: int) -> dict:
    """Schedule in months (forward and backward pass) and critical path of the required units.

    A unit lasts its estimated duration (the longest of its increments), else one wave. Slack is in months; the units
    without slack are critical. A dated target ending after its due month is late."""
    es, ef, dur = _forward(cond, members, placed, F, wave_months)
    out = {"es": es, "ef": ef, "dur": dur, "latest": {}, "slack": {}, "critical": set(), "chain": [], "end": 0,
           "late": []}
    if not req_units:
        return out
    end = max(ef[u] for u in req_units)
    lf = {}
    for u in reversed(list(nx.topological_sort(cond.subgraph(req_units)))):
        succ = [x for x in cond.successors(u) if x in req_units]
        lf[u] = min([lf[x] - dur[x] for x in succ] + [end])
    slack = {u: lf[u] - ef[u] for u in req_units}
    critical = {u for u in req_units if slack[u] == 0}
    out.update({"latest": {u: lf[u] - dur[u] for u in req_units}, "slack": slack, "critical": critical,
                "chain": _chain(cond, members, critical, es, ef, end), "end": end,
                "late": _late(members, req_units, placed, ef, F, start)})
    return out


def _reason(dc: str, L: int, P: dict, F: dict) -> str:
    rq = F["required"].get(dc)
    if rq and L <= RANK[rq["level"]]:
        src = f"obligation '{rq['obligation']}'" if rq.get("from") == "obligation" else "the BP → DC targets"
        return f"Next level toward {rq['level']}, required by {src}."
    gates = [w for w in P["why"].get(dc, []) if w["kind"] == "enabler" and RANK[w["threshold"]] >= L]
    if gates:
        w = gates[0]
        more = f" (and {len(gates) - 1} more)" if len(gates) > 1 else ""
        pct = f", {w['contribution_pct']} %" if w["relation"] == "contribution" else ""
        ref = "; reference relation" if w.get("origin") == "taxonomy" else ""
        return (f"Start threshold of {dsv._label(F, w['for'])} toward {w['for_level']}: {w['threshold']} "
                f"({w['relation']}{pct}; {w['basis']}{ref}){more}.")
    if dc in P["extensions"]:
        return "Scope added by the selected patterns: an extension, after the required increments."
    return "Needed by a capability that relies on it."


def _increment(dc: str, L: int, group: list, g, P: dict, F: dict, cp: dict, unit, placed: dict) -> dict:
    gap = (F["res"]["dcs"].get(dc) or {}).get("gap") or {}
    dims = []
    if dc in F["required"]:
        dims = sorted(d for d, v in gap.items()
                      if v and RANK.get(v[0] if isinstance(v, (list, tuple)) else v, 3) < L)
    is_target = dc in F["required"] and L <= RANK[F["required"][dc]["level"]]
    required = bool(g.nodes[(dc, L)].get("required"))
    origins = {d.get("origin") for _a, _b, d in g.in_edges((dc, L), data=True) if d.get("kind")}
    late = next((x for x in cp["late"] if x["dc"] == dc and x["to"] == LEVEL_OF[L]), None)
    return {"dc": dc, "label": dsv._label(F, dc), "from": LEVEL_OF[L - 1], "to": LEVEL_OF[L],
            "dimensions": dims or ["people", "process", "system", "data"],
            "role": "target" if is_target else ("extension" if not required else "enabler"),
            "required": required, "critical": unit in cp["critical"],
            "slack": cp["slack"].get(unit), "latest_start": cp["latest"].get(unit),
            "reference_only": bool(origins) and origins <= {"taxonomy"} and not is_target,
            "late": late, "attained_now": LEVEL_OF[P["current"][dc]], "group": len(group) > 1,
            "after": sorted({f"{a}→{LEVEL_OF[b]}" for a, b in g.predecessors((dc, L))}),
            "watch": [s for s in P["soft"].get(dc, []) if RANK[F["attained"](s["enabler"])[0]] < L],
            "reason": _reason(dc, L, P, F), "wave": placed[unit],
            "gates": [{"enabler": d["enabler"], "label": dsv._label(F, d["enabler"]), "threshold": LEVEL_OF[b],
                       "basis": d.get("basis"), "relation": d["kind"]}
                      for (_e, b), _n, d in g.in_edges((dc, L), data=True) if d.get("kind")],
            "arbitrated": g.nodes[(dc, L)].get("arbitrated", []),
            "perimeters": g.nodes[(dc, L)].get("perimeters", []),
            "estimate": (F.get("estimates") or {}).get((dc, LEVEL_OF[L])),
            "months": cp["dur"].get(unit), "start": _add_months(cp["start"], cp["es"][unit]).isoformat()[:7],
            "end": _add_months(cp["start"], cp["ef"][unit] - 1).isoformat()[:7]}


def _wave_rows(units: list, notes: list, members: dict, g, P: dict, F: dict, risks: dict, cp: dict,
               placed: dict) -> tuple:
    incs, cons = [], list(notes)
    dated = [dc for u in units for dc, _ in members[u] if _priority(F, risks, dc)[0] != date.max]
    if dated:
        cons.append("Obligation due dates first: " + ", ".join(sorted({dsv._label(F, d) for d in dated})) + ".")
    if any(risks.get(dc) for u in units for dc, _ in members[u]):
        cons.append("Higher risk score first within the wave.")
    est = F.get("estimates") or {}
    if any(est.get((dc, LEVEL_OF[L]), {}).get("reversibility") == "hard" for u in units for dc, L in members[u]):
        cons.append("The more reversible first among comparable increments (DOM-DL P5).")
    groups = 0
    for u in units:
        group = members[u]
        if len(group) > 1:
            groups += 1
            cons.append("Built together (they wait for one another): "
                        + ", ".join(f"{dsv._label(F, dc)} → {LEVEL_OF[L]}" for dc, L in group) + ".")
        incs.extend(_increment(dc, L, group, g, P, F, cp, u, placed) for dc, L in group)
    return incs, cons, groups


def _layer_all(cond, members, F, risks, capacity, req_units, placed) -> list:
    """The required units first, then the deferrable ones after them."""
    layered = _layer(cond, members, F, risks, capacity, units=req_units, placed=placed)
    last = max((n for n, _u, _ in layered), default=0)
    rest = set(cond.nodes) - req_units
    if rest:
        layered += _layer(cond, members, F, risks, capacity, units=rest, first_wave=last + 1, placed=placed)
    return layered


def _waves(layered, members, g, P, F, risks, cp, placed) -> tuple:
    waves, groups = [], 0
    for number, units, notes in layered:
        incs, cons, n_groups = _wave_rows(units, notes, members, g, P, F, risks, cp, placed)
        groups += n_groups
        waves.append({"number": number, "increments": incs, "constraints": cons,
                      "start": min(i["start"] for i in incs) if incs else None,
                      "end": max(i["end"] for i in incs) if incs else None})
    return waves, groups


def _summary(waves, groups, P, F, cp, members, placed, req_units, start) -> dict:
    incs = [i for w in waves for i in w["increments"]]
    required_n = sum(1 for i in incs if i["required"])
    chain = [{"dc": dc, "label": dsv._label(F, dc), "to": LEVEL_OF[L], "wave": placed[u]}
             for u in cp["chain"] for dc, L in members[u]]
    reversibility = any(i.get("estimate") and i["estimate"].get("reversibility") for i in incs)
    return {"waves": len(waves), "increments": len(incs), "groups": groups, "capabilities": len(P["needed"]),
            "required": required_n, "deferrable": len(incs) - required_n,
            "reference_only": sum(1 for i in incs if i["reference_only"]),
            "critical_path": chain, "required_end_months": cp["end"],
            "required_end_wave": max([placed[u] for u in req_units] or [0]),
            "required_end": (_add_months(start, cp["end"] - 1).isoformat()[:7] if cp["end"] else None),
            "late": cp["late"], "start": start.isoformat()[:7],
            "watch": sum(len(i["watch"]) for i in incs), **_costs(waves),
            "not_applied": [] if reversibility
            else ["reversibility: no increment estimated yet (Estimate on an increment)"]}


def compute(db: Session, project_id: int, *, capacity: Optional[int] = None, options: Optional[dict] = None,
            today: Optional[date] = None, start: Optional[date] = None,
            threshold_pct: Optional[int] = None) -> dict:
    """The whole sequence, in memory (nothing stored). threshold_pct overrides D-02 for a variant."""
    today = today or date.today()
    options = clean_options(options)
    rb = dsv.rules(db, project_id)
    p2 = dsv.params_of(rb["D-02"])
    params = {"threshold_pct": threshold_pct or p2["threshold_pct"], "full_rule_pct": p2["full_rule_pct"],
              "capacity": int(capacity) if capacity is not None else None}
    if params["capacity"] is not None and params["capacity"] < 1:
        raise ValueError("The capacity per wave must be at least 1.")
    F = dsv._facts(db, project_id, today)
    from packages.diagnosis.services import estimate_service
    F["estimates"] = estimate_service.current(db, project_id)
    P = plan_increments(db, project_id, F, params, options)
    g = P["graph"]
    risks = _risk_scores(db, project_id)
    cond = nx.condensation(g)
    members = {u: sorted(cond.nodes[u]["members"]) for u in cond.nodes}
    req_units = {u for u in cond.nodes if any(g.nodes[m].get("required") for m in members[u])}
    placed: dict = {}
    layered = _layer_all(cond, members, F, risks, params["capacity"], req_units, placed)
    start = start or _add_months(date(today.year, today.month, 1), 1)
    cp = critical_path(cond, members, placed, req_units, F, start, options["wave_months"])
    cp["start"] = start
    waves, groups = _waves(layered, members, g, P, F, risks, cp, placed)
    summary = _summary(waves, groups, P, F, cp, members, placed, req_units, start)
    return {"params": {**params, "options": options, "rule_versions": {"D-02": rb["D-02"].version}},
            "waves": waves, "summary": summary, "assessment": F["assessment"]}


def _costs(waves: list) -> dict:
    """Estimated build cost of the path, per currency, required and deferrable apart; how many are estimated."""
    cost: dict = {}
    n = est = 0
    for w in waves:
        for i in w["increments"]:
            n += 1
            e = i.get("estimate") or {}
            if e.get("months") or e.get("cost") is not None or e.get("reversibility"):
                est += 1
            if e.get("cost") is not None:
                c = cost.setdefault(e["currency"], {"required": 0.0, "deferrable": 0.0})
                c["required" if i["required"] else "deferrable"] += e["cost"]
    return {"cost": {k: {kk: round(vv, 2) for kk, vv in v.items()} for k, v in cost.items()},
            "estimated": est, "not_estimated": n - est}


def sequence(db: Session, project_id: int, *, capacity: Optional[int] = None, options: Optional[dict] = None,
             user_id=None, today: Optional[date] = None, start: Optional[date] = None) -> DiagSequence:
    """Compute and store a sequence; the previous ones are kept for comparison."""
    res = compute(db, project_id, capacity=capacity, options=options, today=today, start=start)
    seq = DiagSequence(project_id=project_id, assessment_id=res["assessment"].id if res["assessment"] else None,
                       params=json.dumps(res["params"]), created_by=user_id)
    db.add(seq)
    db.flush()
    for w in res["waves"]:
        db.add(DiagWave(sequence_id=seq.id, number=w["number"], increments=json.dumps(w["increments"]),
                        constraints=json.dumps({"notes": w["constraints"], "start": w["start"], "end": w["end"]})))
    seq.summary = json.dumps(res["summary"])
    db.commit()
    return seq


VARIANTS = {
    "chosen": ("The options chosen", {}),
    "feeds_blocking": ("Data flows hold the start", {"feeds_blocking": True}),
    "threshold_50": ("Contribution threshold 50 %", {"_threshold_pct": 50}),
    "without_extensions": ("Required only (no extension)", {"extensions": False}),
}


def variants(db: Session, project_id: int, *, capacity: Optional[int] = None, options: Optional[dict] = None,
             today: Optional[date] = None) -> list:
    """Possible paths: the same situation under other options, computed side by side (nothing stored).
    Each is a proposal; the analyst chooses."""
    base = clean_options(options)
    out = []
    for key, (label, change) in VARIANTS.items():
        opts = {**base, **{k: v for k, v in change.items() if not k.startswith("_")}}
        res = compute(db, project_id, capacity=capacity, options=opts, today=today,
                      threshold_pct=change.get("_threshold_pct"))
        s = res["summary"]
        out.append({"key": key, "label": label, "waves": s["waves"], "increments": s["increments"],
                    "required": s["required"], "deferrable": s["deferrable"], "capabilities": s["capabilities"],
                    "critical_length": len(s["critical_path"]), "required_end": s["required_end"],
                    "late": len(s["late"]), "months_late": max([x["months_late"] for x in s["late"]] or [0]),
                    "months": s.get("required_end_months"), "cost": s.get("cost") or {},
                    "result": res})
    return out


def latest(db: Session, project_id: int) -> Optional[DiagSequence]:
    return (db.query(DiagSequence).filter(DiagSequence.project_id == project_id)
            .order_by(DiagSequence.id.desc()).first())


def waves(db: Session, sequence_id: int) -> list:
    rows = db.query(DiagWave).filter(DiagWave.sequence_id == sequence_id).order_by(DiagWave.number).all()
    out = []
    for w in rows:
        c = safe_json_field(w.constraints, default=[])
        if isinstance(c, list):                       # sequences stored before 30 Nov 2026
            c = {"notes": c, "start": None, "end": None}
        out.append({"number": w.number, "increments": safe_json_field(w.increments, default=[]),
                    "constraints": c["notes"], "start": c.get("start"), "end": c.get("end")})
    return out
