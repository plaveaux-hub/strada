"""
packages/whatif/services/simulation_service.py — the What-If engine. Pure functions on plain data.

snapshot (state_service.build_snapshot) + mutations  →  apply_mutations  →  simulate(checkpoints)

The engine is deterministic and calls no LLM (AI principle P5). It never touches the database.

Levels are commitment levels: absent < basic < on_par < leading. An effect raises a node's level on
a dimension at a date (it never lowers it, except an effect to "absent" — a decommission). An effect
on an anchor whose natives carry their own levels applies to those natives (full coverage) as well.
An effect is HELD while a prerequisite is not met: the source must hold the minimum level on the
same dimension (a prerequisite on "all" applies to every dimension). Prerequisites on an anchor also
apply to its natives. Held effects are released the moment the source reaches the level (cascade);
a prerequisite never met keeps the effect held for good, and the result says which one.
"""
from __future__ import annotations

import copy
import heapq
from datetime import date
from typing import Optional

from core import temporal
from core.models.citizenship.dc_state import commitment_status_for

PPSD = ("people", "process", "system", "data")
RANK = {"absent": 0, "basic": 1, "on_par": 2, "leading": 3}
LEVEL_OF = {v: k for k, v in RANK.items()}
COMMITTED = ("approved", "in_delivery", "delivered", "effect_verified", "on_hold")
CONSUMED = ("delivered", "effect_verified")
MUTATION_TYPES = ("set_level", "set_target", "shift_re", "set_re", "cancel_re", "add_re", "add_effect",
                  "set_effect", "remove_effect", "set_share", "add_prereq", "remove_prereq", "accept_risk")
# Planning assumptions and delays are easy to undo; new commitments, cancellations and changed
# targets are not (DOM-DL P5 — preferential reversibility).
REVERSIBLE = ("set_level", "shift_re", "set_share", "add_effect", "set_effect", "remove_effect",
              "add_prereq", "remove_prereq", "accept_risk")


def _add_months(iso: Optional[str], months: int) -> Optional[str]:
    if not iso:
        return iso
    d = date.fromisoformat(iso)
    m = d.month - 1 + months
    y, m = d.year + m // 12, m % 12 + 1
    import calendar
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1])).isoformat()


def _day(label: Optional[str]) -> Optional[str]:
    """End day of a date written at any precision ("2026-Q3" → 2026-09-30)."""
    p = temporal.period_bounds(label)
    return p[1].isoformat() if p else None


# ── mutations ────────────────────────────────────────────────────────────────

def apply_mutations(snapshot: dict, mutations: list) -> tuple:
    """A copy of the snapshot with the mutations applied, and one note per mutation (applied or
    why not). Unknown nodes, realizations or effects are reported, never raised."""
    s = copy.deepcopy(snapshot)
    notes = []
    s.setdefault("assumptions", [])
    for i, m in enumerate(mutations or []):
        t = m.get("type")
        ok, msg = True, ""
        try:
            if t == "set_level":                      # an assumption: the level is reached at a date
                node, dim, lvl = m["node"], m["dimension"], m["level"]
                if node not in s["nodes"] or dim not in PPSD or lvl not in RANK:
                    raise KeyError("unknown node, dimension or level")
                if m.get("date"):
                    s["effects"].append({"id": f"m{i}", "re": None, "node": node, "dimension": dim, "to_level": lvl,
                                         "date": _day(m["date"]), "via": None, "assumption": True})
                else:
                    s["nodes"][node]["levels"][dim]["current"] = lvl
                    if s["nodes"][node]["kind"] == "native":
                        s["nodes"][node]["own_levels"] = True
            elif t == "set_target":
                node, dim, lvl = m["node"], m["dimension"], m.get("level")
                if node not in s["nodes"] or dim not in PPSD or (lvl and lvl not in RANK):
                    raise KeyError("unknown node, dimension or level")
                s["nodes"][node]["levels"][dim]["target"] = lvl or None
                if s["nodes"][node]["kind"] == "native":
                    s["nodes"][node]["own_levels"] = True
            elif t == "shift_re":
                re_ = s["realizations"][str(m["re"])]
                months = int(m["months"])
                re_["start"], re_["end"] = _add_months(re_["start"], months), _add_months(re_["end"], months)
                for e in s["effects"]:
                    if e["re"] == str(m["re"]):
                        e["date"] = _add_months(e["date"], months)
            elif t == "set_re":
                re_ = s["realizations"][str(m["re"])]
                for k in ("lifecycle", "build_budget", "running_cost", "running_cost_years", "currency"):
                    if k in m and m[k] is not None:
                        re_[k] = m[k]
                for k in ("start", "end"):
                    if m.get(k):
                        re_[k] = _day(m[k]) if k == "end" else (temporal.period_bounds(m[k])[0].isoformat())
            elif t == "cancel_re":
                s["realizations"][str(m["re"])]["lifecycle"] = "cancelled"
            elif t == "add_re":
                key = str(m.get("re") or f"new-{i}")
                s["realizations"][key] = {
                    "id": key, "name": m.get("name") or key, "hypothetical": True,
                    "lifecycle": m.get("lifecycle") or "proposed",
                    "start": temporal.period_bounds(m["start"])[0].isoformat() if m.get("start") else None,
                    "end": _day(m.get("end")),
                    "build_budget": m.get("build_budget"), "running_cost": m.get("running_cost"),
                    "running_cost_years": m.get("running_cost_years"), "currency": m.get("currency") or "—",
                    "actuals": 0.0}
                for j, e in enumerate(m.get("effects") or []):
                    if e.get("node") not in s["nodes"]:
                        raise KeyError(f"unknown node {e.get('node')}")
                    s["effects"].append({"id": f"m{i}e{j}", "re": key, "node": e["node"], "dimension": e["dimension"],
                                         "to_level": e["to_level"],
                                         "date": _day(e.get("date")) or s["realizations"][key]["end"], "via": None})
                for lk in m.get("links") or []:
                    s["links"].append({"re": key, "node": lk["node"], "dc_action": "evolution",
                                       "share": lk.get("share")})
            elif t == "add_effect":
                if m["node"] not in s["nodes"] or str(m["re"]) not in s["realizations"]:
                    raise KeyError("unknown node or realization")
                s["effects"].append({"id": f"m{i}", "re": str(m["re"]), "node": m["node"], "dimension": m["dimension"],
                                     "to_level": m["to_level"], "date": _day(m.get("date")) or
                                     s["realizations"][str(m["re"])]["end"], "via": None})
            elif t in ("set_effect", "remove_effect"):
                hit = [e for e in s["effects"] if e["id"] == m["effect"] or e["id"].startswith(m["effect"] + ":")]
                if not hit:
                    raise KeyError("unknown effect")
                for e in hit:
                    if t == "remove_effect":
                        s["effects"].remove(e)
                    else:
                        if m.get("to_level"):
                            e["to_level"] = m["to_level"]
                        if m.get("date"):
                            e["date"] = _day(m["date"])
            elif t == "set_share":
                hit = [lk for lk in s["links"] if lk["re"] == str(m["re"]) and lk["node"] == m["node"]]
                if not hit:
                    raise KeyError("this realization does not change that DC")
                hit[0]["share"] = m.get("share")
            elif t == "add_prereq":
                if m["source"] not in s["nodes"] or m["target"] not in s["nodes"] or m.get("min_level") not in RANK:
                    raise KeyError("unknown node or level")
                s["prerequisites"] = [p for p in s["prerequisites"] if not (
                    p["source"] == m["source"] and p["target"] == m["target"] and p["dimension"] == m.get("dimension", "all"))]
                s["prerequisites"].append({"source": m["source"], "target": m["target"],
                                           "dimension": m.get("dimension", "all"), "min_level": m["min_level"],
                                           "why": m.get("why", ""), "layer": "scenario"})
            elif t == "remove_prereq":
                before = len(s["prerequisites"])
                s["prerequisites"] = [p for p in s["prerequisites"] if not (
                    p["source"] == m["source"] and p["target"] == m["target"] and p["dimension"] == m.get("dimension", "all"))]
                if len(s["prerequisites"]) == before:
                    raise KeyError("no such prerequisite")
            elif t == "accept_risk":                  # F-06: use the DC below its readiness, risk accepted
                rd = s.setdefault("readiness", {}).get(m["node"])
                if rd is None:
                    raise KeyError("no critical capability expects a readiness of this capability")
                bounds = temporal.period_bounds(m.get("until"))
                if not bounds:
                    raise ValueError("give the end of the acceptance")
                until = bounds[1].isoformat()
                if not rd.get("accepted_until") or until > rd["accepted_until"]:
                    rd["accepted_until"] = until
            else:
                raise KeyError(f"unknown mutation type {t}")
        except (KeyError, ValueError, TypeError) as exc:
            ok, msg = False, str(exc).strip("'")
        notes.append({"index": i, "type": t, "applied": ok, "error": msg or None})
    return s, notes


# ── simulation ───────────────────────────────────────────────────────────────

def _shares(snap: dict) -> dict:
    """(re, node) → fraction of the RE's budget counted for the node (F-01 rule)."""
    by_re: dict = {}
    for lk in snap["links"]:
        by_re.setdefault(lk["re"], []).append(lk)
    out = {}
    for re_, lks in by_re.items():
        explicit = {lk["node"]: lk["share"] / 100 for lk in lks if lk.get("share") is not None}
        rest = [lk["node"] for lk in lks if lk.get("share") is None]
        left = max(0.0, 1 - sum(explicit.values()))
        for n, f in explicit.items():
            out[(re_, n)] = f
        for n in rest:
            out[(re_, n)] = left / len(rest)
    return out


def _budget(snap: dict) -> dict:
    shares = _shares(snap)
    per_node: dict = {}
    totals: dict = {}

    def bucket(d, cur):
        return d.setdefault(cur, {"build": {"allocated": 0.0, "committed": 0.0, "consumed": 0.0},
                                  "run": {"allocated": 0.0, "committed": 0.0, "consumed": 0.0}})
    for (re_id, node), share in shares.items():
        re_ = snap["realizations"].get(re_id)
        if not re_ or re_["lifecycle"] == "cancelled":
            continue
        cur = re_.get("currency") or "—"
        for tgt in (bucket(per_node.setdefault(node, {}), cur), bucket(totals, cur)):
            if re_.get("build_budget") is not None:
                part = re_["build_budget"] * share
                tgt["build"]["allocated"] += part
                if re_["lifecycle"] in COMMITTED:
                    tgt["build"]["committed"] += part
                if re_["lifecycle"] in CONSUMED:
                    tgt["build"]["consumed"] += part
            if re_.get("running_cost") is not None and re_.get("running_cost_years"):
                part = re_["running_cost"] / re_["running_cost_years"] * share
                tgt["run"]["allocated"] += part
                if re_["lifecycle"] in COMMITTED:
                    tgt["run"]["committed"] += part
            tgt["run"]["consumed"] += (re_.get("actuals") or 0.0) * share

    def rnd(d):
        return {c: {k: {kk: round(vv, 2) for kk, vv in v.items()} for k, v in b.items()} for c, b in d.items()}
    return {"totals": rnd(totals), "per_node": {n: rnd(b) for n, b in per_node.items()}}


def simulate(snap: dict, checkpoints: list) -> dict:
    nodes = snap["nodes"]
    today = snap["today"]
    cps = [(c, _day(c)) for c in checkpoints if _day(c)]
    cps.sort(key=lambda x: x[1])

    # natives that carry levels, per anchor (full coverage) — they drive the anchor
    drivers = {k: [nv["key"] for nv in n["natives"] if nv["coverage"] == "full" and nodes[nv["key"]]["own_levels"]]
               for k, n in nodes.items() if n["kind"] == "anchor"}

    state = {k: {d: RANK.get(n["levels"][d]["current"] or "", 0) for d in PPSD} for k, n in nodes.items()}
    unknown_current = {(k, d) for k, n in nodes.items() for d in PPSD if not n["levels"][d]["current"]}
    events: list = []                       # every change: id, node, dim, date, level, cause
    last_event: dict = {}                   # (node, dim) → event id

    def level(node: str, dim: str) -> int:
        dr = drivers.get(node)
        if dr:
            return min(state[n][dim] for n in dr)
        return state[node][dim]

    def applicable(node: str, dim: str) -> list:
        targets = {node} | {a["key"] for a in nodes[node]["anchors"]}
        return [p for p in snap["prerequisites"] if p["target"] in targets and p["dimension"] in (dim, "all")]

    def blockers_of(e: dict) -> list:
        if RANK.get(e["to_level"], 0) == 0:
            return []
        return [p for p in applicable(e["node"], e["dimension"])
                if p["source"] in nodes and level(p["source"], e["dimension"]) < RANK[p["min_level"]]]

    def apply(e: dict, when: str, released_by: list) -> None:
        affected = [e["node"]]
        if nodes[e["node"]]["kind"] == "anchor":
            affected += drivers.get(e["node"], [])
        new = RANK.get(e["to_level"], 0)
        for n in affected:
            old = state[n][e["dimension"]]
            val = new if new == 0 else max(old, new)
            if val != old:
                state[n][e["dimension"]] = val
                ev = {"id": len(events), "node": n, "dimension": e["dimension"], "date": when,
                      "level": LEVEL_OF[val], "from": LEVEL_OF[old], "effect": e["id"], "re": e.get("re"),
                      "assumption": bool(e.get("assumption")), "released_by": released_by}
                events.append(ev)
                last_event[(n, e["dimension"])] = ev["id"]

    effects, skipped = [], []
    for e in snap["effects"]:
        re_ = snap["realizations"].get(e["re"]) if e.get("re") else None
        if re_ and re_["lifecycle"] == "cancelled":
            skipped.append({**e, "reason": "cancelled"})
        elif not e.get("date"):
            skipped.append({**e, "reason": "undated"})
        elif e["node"] not in nodes:
            skipped.append({**e, "reason": "unknown node"})
        else:
            effects.append(e)
    heap = [(max(e["date"], today), i, e) for i, e in enumerate(effects)]
    heapq.heapify(heap)
    waiting: list = []
    held: dict = {}
    seq = len(heap)
    while heap:
        when, _i, e = heapq.heappop(heap)
        blk = blockers_of(e)
        if blk:
            waiting.append(e)
            h = held.setdefault(e["id"], {"effect": e["id"], "re": e.get("re"), "node": e["node"],
                                         "dimension": e["dimension"], "to_level": e["to_level"],
                                         "planned": e["date"], "released": None, "blockers": []})
            h["blockers"] = [{"source": p["source"], "min_level": p["min_level"], "layer": p.get("layer"),
                              "dimension": p["dimension"], "why": p.get("why")} for p in blk]
            continue
        released_by = []
        if e["id"] in held:
            held[e["id"]]["released"] = when
            for b in held[e["id"]]["blockers"]:
                src = b["source"]
                keys = drivers.get(src) or [src]
                ids = [last_event[(k, e["dimension"])] for k in keys if (k, e["dimension"]) in last_event]
                if ids:
                    released_by.append(max(ids))
        apply(e, when, released_by)
        still = []
        for w in waiting:
            if not blockers_of(w):
                seq += 1
                heapq.heappush(heap, (when, seq, w))
            else:
                still.append(w)
        waiting = still

    # ── levels over time, targets, checkpoints ──
    def level_at(node: str, dim: str, day: str) -> int:
        def own(n):
            v = RANK.get(nodes[n]["levels"][dim]["current"] or "", 0)
            for ev in events:
                if ev["node"] == n and ev["dimension"] == dim and ev["date"] <= day:
                    v = RANK[ev["level"]]
            return v
        dr = drivers.get(node)
        return min(own(n) for n in dr) if dr else own(node)

    def first_met(node: str, dim: str, target: int) -> Optional[str]:
        days = sorted({today} | {ev["date"] for ev in events})
        for d in days:
            if level_at(node, dim, d) >= target:
                return d
        return None

    targets = []
    for k, n in nodes.items():
        for d in PPSD:
            tgt = n["levels"][d]["target"]
            if not tgt or tgt not in RANK:
                continue
            fm = first_met(k, d, RANK[tgt])
            row = {"node": k, "label": n["label"], "kind": n["kind"], "dimension": d, "target": tgt,
                   "current": LEVEL_OF[level_at(k, d, today)],
                   "current_unknown": (k, d) in unknown_current and not drivers.get(k),
                   "first_met": fm, "at_stake": k in snap["stake"] or any(
                       a["key"] in snap["stake"] for a in n["anchors"]),
                   "coarse": snap.get("coarse", {}).get(k) or next(
                       (snap.get("coarse", {})[a["key"]] for a in n["anchors"] if a["key"] in snap.get("coarse", {})), None),
                   "driven_by_natives": bool(drivers.get(k)), "at": {}}
            for label, day in cps:
                lv = LEVEL_OF[level_at(k, d, day)]
                row["at"][label] = {"level": lv, "status": commitment_status_for(lv, tgt)}
            targets.append(row)

    summary = []
    for label, day in cps:
        st = [t["at"][label]["status"] for t in targets]
        stake = [t["at"][label]["status"] for t in targets if t["at_stake"]]
        summary.append({"label": label, "end": day, "total": len(st), "met": st.count("met"),
                        "partially_met": st.count("partially_met"), "not_met": st.count("not_met"),
                        "at_stake_total": len(stake), "at_stake_met": stake.count("met")})
    last = summary[-1] if summary else None

    # ── readiness (F-06): highest level whose PPSD profile is held, per checkpoint ──
    rd_snap = snap.get("readiness", {})
    rd_profiles = snap.get("readiness_profiles", {})
    rd_conds = snap.get("readiness_conditions", [])

    def readiness_at(day: str) -> dict:
        """Attained readiness of every anchor at a day, readiness conditions applied (fixpoint)."""
        keys = set(rd_snap) | {c[0] for c in rd_conds} | {c[1] for c in rd_conds}
        att = {}
        for k in keys:
            if k not in nodes:
                continue
            profiles = (rd_snap.get(k) or {}).get("profiles") or rd_profiles.get(k) or {}
            a = 0
            for lv in ("basic", "on_par", "leading"):
                mins = profiles.get(lv, {d: lv for d in PPSD})
                if all(level_at(k, d, day) >= RANK[m] for d, m in mins.items() if m):
                    a = RANK[lv]
            att[k] = a
        moved = True
        while moved:
            moved = False
            for dep, src, kl, jl in rd_conds:
                if dep in att and att.get(src, 0) < RANK[jl] and att[dep] >= RANK[kl]:
                    att[dep] = RANK[kl] - 1
                    moved = True
        return att

    att_by_day = {day: readiness_at(day) for _label, day in cps} if rd_snap else {}
    readiness_rows = []
    for k, rd in rd_snap.items():
        if k not in nodes:
            continue
        row = {"node": k, "label": nodes[k]["label"], "required": rd["required"],
               "accepted_until": rd.get("accepted_until"), "at_stake": k in snap["stake"], "at": {}}
        for label, day in cps:
            att = LEVEL_OF[att_by_day[day].get(k, 0)]
            ok = RANK[att] >= RANK[rd["required"]]
            covered = bool(rd.get("accepted_until") and rd["accepted_until"] >= day)
            row["at"][label] = {"level": att, "status": "ready" if ok else "accepted" if covered else "uncovered"}
        readiness_rows.append(row)
    readiness_rows.sort(key=lambda r: (not r["at_stake"], r["label"]))

    # sufficiency (DOM-DL P3): every DC at stake reaches the readiness its critical capabilities
    # expect at the last checkpoint (or, without an expectation, its targets), possibly under
    # accepted risk; shown, never used to rank.
    sufficient, under_risk = None, False
    if cps:
        last_label = cps[-1][0]
        stake_keys = {t["node"] for t in targets if t["at_stake"]} | {r["node"] for r in readiness_rows if r["at_stake"]}
        if stake_keys:
            sufficient = True
            by_node = {r["node"]: r for r in readiness_rows}
            for key in stake_keys:
                if key in by_node:
                    st = by_node[key]["at"][last_label]["status"]
                    sufficient = sufficient and st != "uncovered"
                    under_risk = under_risk or st == "accepted"
                else:
                    sufficient = sufficient and all(t["at"][last_label]["status"] == "met"
                                                    for t in targets if t["node"] == key)

    # ── critical path: back from the latest target first met by the last checkpoint ──
    last_day = cps[-1][1] if cps else None
    met_by_last = [t for t in targets if t["first_met"] and (last_day is None or t["first_met"] <= last_day)]
    critical = []
    all_met = bool(targets) and len(met_by_last) == len(targets)
    if met_by_last:
        def achieving(t):
            keys = drivers.get(t["node"]) or [t["node"]]
            cands = [ev for ev in events if ev["node"] in keys and ev["dimension"] == t["dimension"]
                     and ev["date"] <= t["first_met"]]
            return max(cands, key=lambda ev: (ev["date"], ev["id"])) if cands else None
        ends = [ev for ev in (achieving(t) for t in met_by_last) if ev is not None]
        # the latest achievement; on the same day, the one that came last in the cascade
        cur = max(ends, key=lambda ev: (ev["date"], ev["id"])) if ends else None
        seen = set()
        while cur is not None and cur["id"] not in seen:
            seen.add(cur["id"])
            critical.append({k: cur[k] for k in ("node", "dimension", "date", "level", "re", "effect", "assumption")}
                            | {"label": nodes[cur["node"]]["label"]})
            nxt = [events[i] for i in cur["released_by"]]
            cur = max(nxt, key=lambda ev: ev["date"]) if nxt else None
        critical.reverse()

    mutations = snap.get("_mutations") or []
    rev = (sum(1 for m in mutations if m.get("type") in REVERSIBLE) / len(mutations)) if mutations else 1.0
    budget = _budget(snap)
    return {
        "checkpoints": summary, "targets": targets, "events": events,
        "held": list(held.values()), "skipped": skipped, "critical_path": critical,
        "last_target_date": (max(t["first_met"] for t in targets) if all_met else None),
        "all_targets_met": all_met, "sufficient": sufficient,
        "sufficient_under_risk": bool(sufficient and under_risk), "readiness": readiness_rows,
        "targets_met_share": (round(last["met"] / last["total"], 3) if last and last["total"] else None),
        "reversibility": round(rev, 3), "budget": budget,
        "stake": snap["stake"], "prerequisites": snap["prerequisites"], "waived": snap.get("waived", []),
        "unanchored": [k for k, n in nodes.items() if n["kind"] == "native" and not n["anchors"]],
    }


def run(snapshot: dict, mutations: list, checkpoints: list) -> dict:
    s, notes = apply_mutations(snapshot, mutations)
    s["_mutations"] = [m for m, n in zip(mutations or [], notes) if n["applied"]]
    result = simulate(s, checkpoints)
    result["mutation_notes"] = notes
    return result


# ── comparison ───────────────────────────────────────────────────────────────

def compare(results: dict) -> dict:
    """results: {scenario id: result}. Pareto front over: share of targets met (max), date of the
    last target met (min; never = worst), build budget allocated (min, only when every scenario
    has the same single currency), reversibility (max). Sufficiency is shown, not used to rank."""
    curs = {tuple(sorted(r["budget"]["totals"])) for r in results.values()}
    one_cur = len(curs) == 1 and len(next(iter(curs), ())) == 1
    cur = next(iter(next(iter(curs)))) if one_cur else None

    def crit(r):
        c = [r["targets_met_share"] or 0.0,
             -(date.fromisoformat(r["last_target_date"]).toordinal() if r["last_target_date"] else 10 ** 7),
             r["reversibility"]]
        if one_cur:
            c.append(-r["budget"]["totals"][cur]["build"]["allocated"])
        return c

    vals = {k: crit(r) for k, r in results.items()}

    def dominates(a, b):
        return all(x >= y for x, y in zip(a, b)) and any(x > y for x, y in zip(a, b))
    front = [k for k in vals if not any(dominates(vals[o], vals[k]) for o in vals if o != k)]
    return {"front": front, "currency": cur, "budget_compared": one_cur}
