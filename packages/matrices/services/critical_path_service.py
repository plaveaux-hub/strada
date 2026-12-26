"""
Critical path of the Data Office roadmap: realizations against the Data Capabilities they need.

Everything is computed from what STRADA already holds, never stored:

* the dates of each realization — its plan (``REPlan``: forecast, else baseline);
* what each realization brings to a capability, on which PPSD dimension and when (``REEffect``,
  current rows; an effect on an L2 or a macro process covers the capabilities below it, as in the
  realization detail; an effect without a date counts at the end of its realization);
* what each realization relies on (``DCRELink.reliance``) and at which level (``required_level``,
  Basic when not given);
* where each capability stands today, per dimension (``DCStateIndicator``, as Readiness reads it);
* when a capability "holds" a level: its PPSD levels meet the readiness profile of that level
  (project profile > DOM profile > generic profile, exactly as in Readiness);
* the precedence relations in force for the project (``relations_service.effective``): raising A to
  level L needs each B that A depends on at the readiness condition of the relation, or one level
  below L and at least Basic (start threshold: no tunnel effect). Only strong relations (weight 4-5,
  the enabler contributes more than 60 %) or relations with an explicit readiness condition hold a
  start back; weaker citations inform without constraining.

A realization may start the month after the capabilities it requires hold the level it needs. When
another realization brings that level, the second depends on the first — on the effect, not on its
end. The critical path is the usual forward/backward pass over these dependencies; a realization
without float moves the end of the roadmap month for month.

Two schedules are returned: the plan as entered (where a realization may start too early — a
conflict) and the plan with every required dependency honoured. A what-if delay (months per
realization) is applied to both: in the plan as entered it pushes only the dependants that were on
time before the delay.
"""
from __future__ import annotations

from datetime import date
from typing import Optional

from sqlalchemy.orm import Session

from core.models import (
    DCRELink, DCStateIndicator, DOMNode, ProjectEdge, ProjectNode, REEffect, REPlan,
)

PPSD = ("people", "process", "system", "data")
RANK = {"absent": 0, "basic": 1, "on_par": 2, "leading": 3}
LEVEL_OF = {v: k for k, v in RANK.items()}
IMPACT_WEIGHT = {"critical": 5, "highly_significant": 4, "significant": 3, "some_value": 2, "no_value": 1}
MAX_PASSES = 200
STRONG = 4          # DOM precedence weight from which a dependency holds a start back (enabler > 60 %)


def month_index(d: date) -> int:
    return d.year * 12 + d.month - 1


def month_label(m: Optional[int]) -> Optional[str]:
    return None if m is None else f"{m // 12}-{m % 12 + 1:02d}"


# ── loading ─────────────────────────────────────────────────────────────────────

def load(db: Session, project_id: int) -> dict:
    """Everything the computation reads, in plain structures (the pure part below is testable alone)."""
    from packages.readiness.services.readiness_service import profile_layers
    from packages.readiness.services import relations_service as rs

    re_nodes = db.query(ProjectNode).filter(ProjectNode.project_id == project_id,
                                            ProjectNode.level == "realization").order_by(ProjectNode.id).all()
    plans = {p.re_node_id: p for p in db.query(REPlan).filter(REPlan.project_id == project_id).all()}
    res, unplanned = [], []
    for n in re_nodes:
        p = plans.get(n.id)
        s = (p.forecast_start or p.baseline_start) if p else None
        e = (p.forecast_end or p.baseline_end) if p else None
        if p is not None and p.lifecycle == "cancelled":
            continue
        item = {"id": n.id, "name": n.name, "subtype": n.node_subtype or "", "lifecycle": p.lifecycle if p else None,
                "tolerance_days": p.slippage_tolerance_days if p else None}
        if s and e:
            res.append({**item, "s": month_index(s), "e": month_index(e),
                        "baseline_s": month_index(p.baseline_start) if p.baseline_start else None,
                        "baseline_e": month_index(p.baseline_end) if p.baseline_end else None})
        else:
            has_labels = p is not None and any((p.baseline_start_label, p.baseline_end_label,
                                                p.forecast_start_label, p.forecast_end_label))
            why = "no_plan" if p is None else ("unreadable" if has_labels else "no_dates")
            gantt = " → ".join(x or "?" for x in (n.roadmap_start, n.roadmap_end)) \
                if (n.roadmap_start or n.roadmap_end) else None
            unplanned.append({**item, "why": why, "gantt": gantt,
                              "labels": " → ".join(x or "?" for x in (
                                  p.forecast_start_label or p.baseline_start_label,
                                  p.forecast_end_label or p.baseline_end_label)) if has_labels else None})
    planned = {r["id"]: r for r in res}

    effects = []
    for ef in db.query(REEffect).filter(REEffect.project_id == project_id, REEffect.superseded_at.is_(None)).all():
        r = planned.get(ef.re_node_id)
        if r is None or ef.to_level not in RANK or ef.dimension not in PPSD:
            continue
        m = month_index(ef.effect_date) if ef.effect_date else r["e"]
        effects.append({"re": ef.re_node_id, "dc": ef.dom_node_id, "dim": ef.dimension,
                        "lvl": RANK[ef.to_level], "m": max(r["s"], min(m, r["e"]))})

    links = []
    for lk in db.query(DCRELink).filter(DCRELink.project_id == project_id, DCRELink.dc_node_id.isnot(None),
                                                 DCRELink.reliance.isnot(None)).all():
        if lk.re_node_id in planned:
            links.append({"re": lk.re_node_id, "dc": lk.dc_node_id, "rel": lk.reliance,
                          "crit": lk.criticality, "lvl": RANK.get(lk.required_level or "basic", 1),
                          "lvl_default": lk.required_level is None})
    idf = {}
    for e in db.query(ProjectEdge).filter(ProjectEdge.project_id == project_id, ProjectEdge.matrix_type == "IDF").all():
        if e.source_type == "dom_node" and e.target_type == "project_node":
            try:
                idf[(e.source_id, int(e.target_id))] = IMPACT_WEIGHT.get(e.impact or "", None)
            except (TypeError, ValueError):
                pass
    for lk in links:
        lk["idf"] = idf.get((lk["dc"], lk["re"]))

    current = {}
    for ind in db.query(DCStateIndicator).filter(DCStateIndicator.project_id == project_id, DCStateIndicator.dc_anchor_id.isnot(None),
                                                 DCStateIndicator.dimension == "ppsd").all():
        if ind.ppsd_sub in PPSD and ind.current_level in RANK:
            current.setdefault(ind.dc_anchor_id, {})[ind.ppsd_sub] = ind.current_level

    precedence = []
    for r in rs.effective(db, project_id):
        if r["layer"] != "precedence":
            continue
        precedence.append({"a": r["source"], "b": r["target"], "for_level": r.get("for_level"),
                           "min": r.get("min_source_level"), "w": r.get("weight") or 3})

    effects, links, precedence, anchor_of, native_names = _to_units(db, project_id, planned, effects, links,
                                                                    current, precedence)
    ids = {x["dc"] for x in effects} | {x["dc"] for x in links} | {p["b"] for p in precedence
                                                                     if p["a"] in {x["dc"] for x in effects}}
    nodes = {n.id: n for n in db.query(DOMNode).all()}
    ancestors = {}
    for i in ids | set(current):
        chain, cur = [], nodes.get(i)
        while cur is not None and cur.parent_id:
            chain.append(cur.parent_id)
            cur = nodes.get(cur.parent_id)
        ancestors[i] = chain
    project_rows, taxonomy = profile_layers(db, project_id)
    dcs = {i: _dc_entry(i, nodes, anchor_of, native_names) for i in ids}
    return {"res": res, "unplanned": unplanned, "effects": effects, "links": links, "current": current,
            "precedence": precedence, "ancestors": ancestors, "dcs": dcs, "anchor_of": anchor_of,
            "profiles": (project_rows, taxonomy)}


def _dc_entry(i: str, nodes: dict, anchor_of: dict, native_names: dict) -> dict:
    """A capability of the critical path: an anchor, or a native labelled with its anchor (V75-7)."""
    a = anchor_of.get(i, i)
    if i in native_names:
        label, level = f"{native_names[i]} ({nodes[a].label_en if a in nodes else a})", "native"
    else:
        label, level = (nodes[i].label_en, nodes[i].level) if i in nodes else (i, "")
    return {"id": i, "label": label, "dom": a.split(".")[0], "level": level, "native": i in native_names,
            "anchor": a}


def _to_units(db: Session, project_id: int, planned: dict, effects: list, links: list, current: dict,
              precedence: list) -> tuple:
    """V75-7 (per native, no aggregate): an anchor with natives is replaced by its natives.

    * links: a native's own realization links; a link still on such an anchor counts for each of its natives;
    * effects (recorded on anchors): an effect on such an anchor reaches the natives the realization changes
      (its native links with an action), else each native of the anchor;
    * levels: each native's own; precedence relations between anchors apply to their members;
    * a native is read on its anchor's readiness profiles.
    Returns (effects, links, precedence, {native key: anchor}, {native key: name})."""
    from packages.dc_dashboard.services import unit_service as us
    nba = us.natives_by_anchor(db, project_id)
    if not nba:
        return effects, links, precedence, {}, {}
    anchor_of, names = {}, {}
    for a, lst in nba.items():
        for n in lst:
            anchor_of.setdefault(us.native_key(n.id), a)
            names[us.native_key(n.id)] = n.name

    def members(dc):
        return [us.native_key(n.id) for n in nba[dc]] if dc in nba else [dc]

    idf_of = {(lk["dc"], lk["re"]): lk["idf"] for lk in links}
    out_links, changes, seen = [], {}, set()
    for lk in db.query(DCRELink).filter(DCRELink.project_id == project_id, DCRELink.native_id.isnot(None)).all():
        k = us.native_key(lk.native_id)
        if lk.dc_action:
            changes.setdefault(lk.re_node_id, set()).add(k)
        if lk.re_node_id in planned and lk.reliance:
            seen.add((k, lk.re_node_id))
            out_links.append({"re": lk.re_node_id, "dc": k, "rel": lk.reliance, "crit": lk.criticality,
                              "lvl": RANK.get(lk.required_level or "basic", 1), "lvl_default": lk.required_level is None,
                              "idf": idf_of.get((anchor_of.get(k), lk.re_node_id))})
    for lk in links:
        for m in members(lk["dc"]):
            if (m, lk["re"]) not in seen:
                seen.add((m, lk["re"]))
                out_links.append({**lk, "dc": m})
    out_effects = []
    for e in effects:
        if e["dc"] not in nba:
            out_effects.append(e)
            continue
        own = [m for m in members(e["dc"]) if m in changes.get(e["re"], set())]
        out_effects.extend({**e, "dc": m} for m in (own or members(e["dc"])))
    for k, lv in us.unit_indicators(db, project_id,
                                    [{"key": k, "kind": "native", "native_id": us.native_id_of(k)} for k in names],
                                    ["ppsd"]).items():
        cur = {r.ppsd_sub: r.current_level for r in lv if r.ppsd_sub in PPSD and r.current_level in RANK}
        if cur:
            current[k] = cur
    out_prec = [{**p, "a": a, "b": b} for p in precedence for a in members(p["a"]) for b in members(p["b"])]
    return out_effects, out_links, out_prec, anchor_of, names


# ── pure part ───────────────────────────────────────────────────────────────────

class Model:
    def __init__(self, data: dict):
        from packages.readiness.services.readiness_service import profile_for
        self.d = data
        self.re = {r["id"]: r for r in data["res"]}
        self.project_rows, self.taxonomy = data["profiles"]
        self._profile_for = profile_for
        self._mins = {}

    # where a DC stands today, per dimension (an L3 tracked on its L2 reads the L2)
    def today(self, dc: str) -> dict:
        cur = self.d["current"].get(dc)
        if not cur:
            for a in self.d["ancestors"].get(dc, []):
                if self.d["current"].get(a):
                    cur = self.d["current"][a]
                    break
        return {k: RANK[v] for k, v in (cur or {}).items()}

    def mins(self, dc: str, lvl: int) -> dict:
        key = (dc, lvl)
        if key not in self._mins:
            anchor = self.d.get("anchor_of", {}).get(dc, dc)          # a native reads its anchor's profiles
            prof = self._profile_for(anchor, LEVEL_OF[lvl], self.project_rows, self.taxonomy)
            self._mins[key] = {d: RANK[m] for d, m in prof["mins"].items() if m}
        return self._mins[key]

    def holds(self, dims: dict, dc: str, lvl: int) -> bool:
        return all(dims.get(d, 0) >= m for d, m in self.mins(dc, lvl).items())

    def attained(self, dims: dict, dc: str) -> int:
        best = 0
        for lvl in (1, 2, 3):
            if self.holds(dims, dc, lvl):
                best = lvl
        return best

    def events(self, dc: str, S: dict, exclude=None) -> list:
        covers = {dc, *self.d["ancestors"].get(dc, [])}
        out = []
        for e in self.d["effects"]:
            if e["dc"] in covers and e["re"] != exclude and e["re"] in S:
                out.append((S[e["re"]] + (e["m"] - self.re[e["re"]]["s"]), e))
        return sorted(out, key=lambda x: x[0])

    def ready(self, dc: str, lvl: int, S: dict, exclude=None):
        """(month the DC holds lvl, RE whose effect completes it, effect) | ("baseline",) | ("gap",)."""
        dims = self.today(dc)
        if self.holds(dims, dc, lvl):
            return ("baseline",)
        for m, e in self.events(dc, S, exclude):
            dims[e["dim"]] = max(dims.get(e["dim"], 0), e["lvl"])
            if self.holds(dims, dc, lvl):
                return (m + 1, e["re"], e)
        return ("gap",)

    def needs(self) -> list:
        out = [{"kind": "reliance", "re": l["re"], "dc": l["dc"], "lvl": l["lvl"], "rel": l["rel"],
                "crit": l["crit"], "idf": l["idf"], "lvl_default": l["lvl_default"]} for l in self.d["links"]]
        derived = {}
        for e in self.d["effects"]:
            for p in self.d["precedence"]:
                if p["a"] != e["dc"]:
                    continue
                if not (p["for_level"] and p["min"]) and (p["w"] or 0) < STRONG:
                    continue          # a weak citation informs, it does not hold a start back
                if p["for_level"] and p["min"]:
                    if e["lvl"] < RANK.get(p["for_level"], 9):
                        continue
                    thr = RANK.get(p["min"], 1)
                else:
                    thr = max(1, e["lvl"] - 1)
                key = (e["re"], p["b"])
                if key not in derived or derived[key]["lvl"] < thr:
                    derived[key] = {"kind": "derived", "re": e["re"], "dc": p["b"], "lvl": thr, "rel": "required",
                                    "crit": None, "idf": None, "via": e["dc"], "via_lvl": e["lvl"], "lvl_default": False}
        return out + list(derived.values())

    def deps(self, S: dict) -> list:
        out = []
        for n in self.needs():
            if n["kind"] == "derived":
                # raising A needs B: when the realization itself brings B there, it is its own sequencing
                own = self.ready(n["dc"], n["lvl"], {n["re"]: S[n["re"]]}, exclude=None)
                if own[0] not in ("baseline", "gap") and own[1] == n["re"]:
                    out.append({**n, "status": "internal"})
                    continue
            r = self.ready(n["dc"], n["lvl"], S, exclude=n["re"])
            if r[0] == "baseline":
                out.append({**n, "status": "baseline"})
            elif r[0] == "gap":
                out.append({**n, "status": "gap"})
            else:
                ready, frm, e = r
                out.append({**n, "status": "dep", "from": frm, "ready": ready,
                            "lag": (e["m"] - self.re[frm]["s"]) + 1, "slack": S[n["re"]] - ready})
        return out

    def cycles(self) -> list:
        """Groups of realizations that need each other (in the plan as entered): co-dependent, they
        progress together; none of them is pushed by another of the group."""
        import networkx as nx
        g = nx.DiGraph()
        S = {i: r["s"] for i, r in self.re.items()}
        for d in self.deps(S):
            if d["status"] == "dep" and d["rel"] == "required":
                g.add_edge(d["from"], d["re"])
        return [sorted(c) for c in nx.strongly_connected_components(g) if len(c) > 1]

    def schedule(self, honour: bool, delays: Optional[dict] = None, plan_slack: Optional[dict] = None) -> dict:
        delays = delays or {}
        S = {i: r["s"] + int(delays.get(i, 0)) for i, r in self.re.items()}
        group = {}
        for k, c in enumerate(self.cycles()):
            for i in c:
                group[i] = k
        co = lambda d: d["from"] in group and group.get(d["re"]) == group[d["from"]]  # noqa: E731
        if honour or any(delays.values()):
            for _ in range(MAX_PASSES):
                moved = False
                for d in self.deps(S):
                    if d["status"] != "dep" or d["rel"] != "required" or S[d["re"]] >= d["ready"] or co(d):
                        continue
                    if honour or (plan_slack or {}).get(_key(d), -1) >= 0:
                        S[d["re"]] = d["ready"]
                        moved = True
                if not moved:
                    break
        D = self.deps(S)
        for d in D:
            if d["status"] == "dep" and co(d):
                d["co"] = True
        dur = {i: r["e"] - r["s"] + 1 for i, r in self.re.items()}
        E = max((S[i] + dur[i] - 1 for i in S), default=None)
        hard = [d for d in D if d["status"] == "dep" and d["rel"] == "required" and not d.get("co")]
        LS = {i: E - dur[i] + 1 for i in S} if E is not None else {}
        for _ in range(MAX_PASSES):
            ch = False
            for d in hard:
                v = LS[d["re"]] - d["lag"]
                if v < LS[d["from"]]:
                    LS[d["from"]] = v
                    ch = True
            if not ch:
                break
        F = {i: LS[i] - S[i] for i in S}
        crit = sorted(i for i in S if F[i] <= 0)
        return {"S": S, "D": D, "E": E, "F": F, "crit": crit, "dur": dur,
                "cycles": [sorted(c) for c in {tuple(sorted(i for i in group if group[i] == k)) for k in set(group.values())}]}

    def chain(self, sch: dict) -> list:
        if not sch["S"]:
            return []
        last = max(sch["S"], key=lambda i: sch["S"][i] + sch["dur"][i])
        out, cur, seen = [last], last, {last}
        for _ in range(len(sch["S"])):
            nxt = [d for d in sch["D"] if d["status"] == "dep" and d["rel"] == "required" and not d.get("co") and d["re"] == cur
                   and d["from"] in sch["crit"] and d["slack"] <= 0 and d["from"] not in seen]
            if not nxt:
                break
            cur = min(nxt, key=lambda d: d["slack"])["from"]
            out.insert(0, cur)
            seen.add(cur)
        return out

    def timeline(self, dc: str, S: dict) -> list:
        dims = self.today(dc)
        steps = [{"m": None, "lvl": self.attained(dims, dc), "dims": dict(dims), "re": None}]
        for m, e in self.events(dc, S):
            dims[e["dim"]] = max(dims.get(e["dim"], 0), e["lvl"])
            lvl = self.attained(dims, dc)
            steps.append({"m": m + 1, "lvl": lvl, "dims": dict(dims), "re": e["re"], "dim": e["dim"], "to": e["lvl"]})
        return steps


def _key(d: dict) -> str:
    return f'{d["kind"]}|{d["re"]}|{d["dc"]}|{d["lvl"]}'


def compute(data: dict, delays: Optional[dict] = None) -> dict:
    """Plan as entered and plan with dependencies honoured, both with the what-if delays."""
    m = Model(data)
    base = m.schedule(honour=False)
    plan_slack = {_key(d): d["slack"] for d in base["D"] if d["status"] == "dep"}
    plan = m.schedule(honour=False, delays=delays, plan_slack=plan_slack) if delays else base
    hon = m.schedule(honour=True, delays=delays)
    plan_end = max((r["e"] for r in data["res"]), default=None)

    def ser(sch):
        return {
            "start": {str(i): v for i, v in sch["S"].items()},
            "float": {str(i): v for i, v in sch["F"].items()},
            "critical": sch["crit"], "end": sch["E"], "chain": m.chain(sch), "cycles": sch["cycles"],
            "deps": [{k: v for k, v in d.items()} for d in sch["D"]],
            "timelines": {dc: m.timeline(dc, sch["S"]) for dc in data["dcs"]},
        }

    return {
        "res": data["res"], "unplanned": data["unplanned"], "dcs": list(data["dcs"].values()),
        "effects": data["effects"], "plan_end": plan_end,
        "diag": {"needs": sum(1 for x in data["links"] if x["rel"] == "required"),
                 "links": len(data["links"]), "effects": len(data["effects"])},
        "today": month_index(date.today()),
        "plan": ser(plan), "honoured": ser(hon),
    }


def _milestones(db: Session, project_id: int) -> list:
    """Major milestones as month indexes; they move with their realization's bar (m114)."""
    from packages.matrices.services import re_milestone_service as ms
    out = []
    for m in ms.list_for(db, project_id=project_id):
        if m["date"] and m["status"] != "cancelled":
            out.append({"re": m["re_node_id"], "m": month_index(date.fromisoformat(m["date"])), "name": m["name"],
                        "kind": m["kind"], "status": m["status"], "overdue": m["overdue"], "label": m["date_label"]})
    return out


def project_critical_path(db: Session, project_id: int, delays: Optional[dict] = None) -> dict:
    res = compute(load(db, project_id), delays)
    res["milestones"] = _milestones(db, project_id)
    return res
