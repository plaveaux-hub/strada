"""
diagnosis_service — X-3: the project's rule base and the diagnosis run (rules D-01 to D-07).

Every rule is deterministic, versioned and overridable per project (admin only, with a why). A run reads
the readiness of the capabilities, the DC relations in force (contribution layer included), the current
assessment (hypotheses, obligations, scope) and the realization plans, and writes findings with the
facts they rest on. Nothing here writes a level, approves a realization or accepts a risk.

D-01  Attained readiness below required readiness (BP → DC targets, or an obligation when no target).
D-02  An enabler contributing ≥ threshold is below its start threshold for the target (no tunnel effect:
      the threshold, not the enabler's full readiness).
D-03  A "typically weak" hypothesis left unknown on a target or on a ≥ threshold enabler of a target.
D-04  A hypothesis refuted with evidence while the levels say the opposite.
D-05  An obligation with a due date whose targets have no approved realization bringing the level in time.
D-06  Declared PPSD target above the required readiness profile (over-investment, DOM-DL P3).
D-07  Several ≥ threshold enablers in one strongly connected component, all weak: built together.
D-08  Tunnel effect (X-4): a realization plan makes a capability wait for an enabler's completion although
      the enabler reaches the start threshold earlier — the capability could start sooner.
"""
from __future__ import annotations
from core.timeutil import utcnow

import json
from datetime import date
from typing import Optional

import networkx as nx
from sqlalchemy.orm import Session

from core.models import (
    SEVERITIES, DiagFinding, DiagRule, DiagRun, DOMNode, REEffect, REPlan,
)
from core.models.citizenship.dc_state import DCStateIndicator
from packages.diagnosis.services import intake_service as intake
from core.ai_json import safe_json_field

RANK = {"absent": 0, "basic": 1, "on_par": 2, "leading": 3}
LEVEL_OF = {v: k for k, v in RANK.items()}
PPSD = ("people", "process", "system", "data")
APPROVED = ("approved", "in_delivery", "delivered", "effect_verified")

DEFAULT_RULES = {
    "D-01": {"params": {}, "title": "Readiness gap"},
    "D-02": {"params": {"threshold_pct": 60, "full_rule_pct": 75}, "title": "Hidden dependency on an enabler"},
    "D-03": {"params": {"threshold_pct": 60}, "title": "Unverified assumption on the critical path"},
    "D-04": {"params": {}, "title": "Evidence and levels disagree"},
    "D-05": {"params": {"soon_days": 180}, "title": "Obligation not covered by the plan"},
    "D-06": {"params": {}, "title": "Over-investment"},
    "D-07": {"params": {"threshold_pct": 60}, "title": "Co-dependent cluster"},
    "D-08": {"params": {"threshold_pct": 60, "full_rule_pct": 75, "slack_days": 30}, "title": "Tunnel effect"},
    "D-09": {"params": {"min_impact": 4}, "title": "Generic readiness profile on a priority path"},
}
PARAM_BOUNDS = {"threshold_pct": (1, 100), "full_rule_pct": (1, 100), "soon_days": (0, 3650),
                "slack_days": (0, 365), "min_impact": (1, 5)}


# ── rule base ────────────────────────────────────────────────────────────────

def ensure_rules(db: Session, project_id: int) -> None:
    """Copy the default rules into the project on first use."""
    have = {r.rule_id for r in db.query(DiagRule.rule_id).filter(DiagRule.project_id == project_id)}
    for rid, d in DEFAULT_RULES.items():
        if rid not in have:
            db.add(DiagRule(project_id=project_id, rule_id=rid, version=1, enabled=True, severity=None,
                            params=json.dumps(d["params"]), why="Default rule shipped with STRADA."))
    db.commit()


def rules(db: Session, project_id: int) -> dict:
    ensure_rules(db, project_id)
    return {r.rule_id: r for r in db.query(DiagRule).filter(DiagRule.project_id == project_id,
                                                             DiagRule.superseded_at.is_(None))}


def history(db: Session, project_id: int, rule_id: str) -> list:
    return (db.query(DiagRule).filter(DiagRule.project_id == project_id, DiagRule.rule_id == rule_id)
            .order_by(DiagRule.version.desc()).all())


def params_of(rule: DiagRule) -> dict:
    p = dict(DEFAULT_RULES[rule.rule_id]["params"])
    try:
        p.update(safe_json_field(rule.params, default={}))
    except ValueError:
        pass
    return p


def update_rule(db: Session, project_id: int, rule_id: str, *, enabled: bool, severity: Optional[str],
                params: dict, why: str, user_id=None) -> DiagRule:
    """A new version of the rule; the previous one is kept, closed."""
    if rule_id not in DEFAULT_RULES:
        raise ValueError("Unknown rule.")
    if not (why or "").strip():
        raise ValueError("Say why the rule changes.")
    if severity not in (None, "", *SEVERITIES):
        raise ValueError(f"Invalid severity. Allowed: {SEVERITIES}")
    clean = {}
    for k, default in DEFAULT_RULES[rule_id]["params"].items():
        v = params.get(k, default)
        try:
            v = int(v)
        except (TypeError, ValueError):
            raise ValueError(f"{k} must be a whole number.")
        lo, hi = PARAM_BOUNDS[k]
        if not lo <= v <= hi:
            raise ValueError(f"{k} must be between {lo} and {hi}.")
        clean[k] = v
    cur = rules(db, project_id)[rule_id]
    cur.superseded_at = utcnow()
    row = DiagRule(project_id=project_id, rule_id=rule_id, version=cur.version + 1, enabled=bool(enabled),
                   severity=severity or None, params=json.dumps(clean), why=why.strip(), created_by=user_id)
    db.add(row)
    db.commit()
    return row


# ── facts ────────────────────────────────────────────────────────────────────

def _facts(db: Session, project_id: int, today: date) -> dict:
    from packages.readiness.services import readiness_service as rsv
    from packages.readiness.services import relations_service as rel
    res = rsv.compute(db, project_id, today)
    project_rows, taxonomy = rsv.profile_layers(db, project_id)
    nodes = {n.id: n for n in db.query(DOMNode).all()}
    current = {}
    for ind in db.query(DCStateIndicator).filter(DCStateIndicator.project_id == project_id, DCStateIndicator.dc_anchor_id.isnot(None),
                                                 DCStateIndicator.dimension == "ppsd"):
        if ind.ppsd_sub in PPSD and ind.current_level in RANK:
            current.setdefault(ind.dc_anchor_id, {})[ind.ppsd_sub] = ind.current_level

    def attained(dc: str) -> tuple:
        """(level, assessed): the readiness row when there is one, else the levels (an L3 reads its L2).
        V75-7: a native has its own row; an anchor with natives has no level of its own — read as an enabler
        or a relation end, it is held only at the level each of its natives holds (as readiness conditions)."""
        if dc in res["dcs"]:
            r = res["dcs"][dc]
            if r["own"] == "natives":
                rows = [res["dcs"][k] for k in r["natives"] if k in res["dcs"]]
                if not rows:
                    return "absent", False
                return (min((x["attained"] for x in rows), key=lambda v: RANK[v]),
                        all(bool(x["current"]) for x in rows))
            return r["attained"], bool(r["current"])
        cur = current.get(dc) or current.get(getattr(nodes.get(dc), "parent_id", None)) or {}
        return rsv.attained(dc, cur, project_rows, taxonomy), bool(cur)

    assessment = intake.current_assessment(db, project_id)
    # V75-7: requirements are held per unit — an anchor with natives is replaced by its natives
    required = {dc: {"level": r["required"], "from": "targets"} for dc, r in res["dcs"].items()
                if r["required"] and r["own"] != "natives"}
    obligations = intake.selected_obligations(db, assessment)
    for pat, o in obligations:
        for anchor in intake.obligation_anchors(o):
            row = res["dcs"].get(anchor)
            for a in (row["natives"] if row and row["own"] == "natives" else [anchor]):
                if a not in required or required[a]["from"] == "obligation" and RANK[o.required_level] > RANK[required[a]["level"]]:
                    required[a] = {"level": o.required_level, "from": "obligation", "obligation_id": o.id,
                                   "obligation": o.obligation, "pattern": pat.name}
    contrib = [r for r in rel.effective(db, project_id) if r["type"] == "enabled_by"]
    hyps = intake.hypotheses(db, assessment.id) if assessment else []
    return {"res": res, "nodes": nodes, "attained": attained, "required": required, "contrib": contrib,
            "assessment": assessment, "obligations": obligations, "hypotheses": hyps,
            "scope": intake.scope_anchors(db, assessment), "current": current,
            "arbitrations": arbitrations(db, project_id)}


def _label(F, dc):
    n = F["nodes"].get(dc)
    return n.label_en if n is not None else F["res"]["labels"].get(dc, dc)


ARBITRATED = "analyst arbitration"


def start_threshold(target_level: str, pct: float, rel: dict, full_rule_pct: int, arb: Optional[dict] = None) -> tuple:
    """Level the enabler must hold for the target to *start* toward target_level (SPEC §6.3).

    The analyst's arbitration of that step comes first (author, 30 Nov 2026: every prerequisite holds, subject to
    the necessary and sufficient arbitrated by an analyst); "absent" means not necessary for this step."""
    a = (arb or {}).get((rel.get("source"), rel.get("target"), target_level))
    if a is not None:
        if a.get("perimeter"):              # sufficient on that perimeter: the target starts there, partially
            return "absent", ARBITRATED
        return (a["min_level"] or "absent"), ARBITRATED
    if rel.get("min_source_level") and rel.get("for_level") in (None, target_level):
        return rel["min_source_level"], "project refinement"
    if pct < full_rule_pct:
        return "basic", f"default rule: contribution below {full_rule_pct} %"
    return LEVEL_OF[max(1, RANK[target_level] - 1)], "default rule: one level below, at least Basic"


# ── rules ────────────────────────────────────────────────────────────────────

def _d01(F, p):
    for dc, rq in F["required"].items():
        att, assessed = F["attained"](dc)
        if RANK[att] >= RANK[rq["level"]]:
            continue
        r = F["res"]["dcs"].get(dc)
        miss = RANK[rq["level"]] - RANK[att]
        status = r["status"] if r else "uncovered"
        sev = "low" if status == "accepted" else "high" if miss >= 2 or status == "uncovered" else "medium"
        yield dict(key=f"D-01|{dc}", dc=dc, related=[], severity=sev,
                   facts={"attained": att, "required": rq["level"], "required_from": rq["from"],
                          "obligation": rq.get("obligation"), "gap": (r or {}).get("gap", {}),
                          "assessed": assessed, "status": status,
                          "exposure": {k: len(v) for k, v in (r or {}).get("exposure", {}).items()}},
                   message=f"{_label(F, dc)} holds {att} where {rq['level']} is required.")


def _enablers(F, thr):
    by_target = {}
    for c in F["contrib"]:
        if (c["weight"] or 0) >= thr:
            by_target.setdefault(c["target"], []).append(c)
    return by_target


def _d02(F, p):
    by_t = _enablers(F, p["threshold_pct"])
    for t, rq in F["required"].items():
        for c in by_t.get(t, []):
            e = c["source"]
            if e == t:
                continue
            need, basis = start_threshold(rq["level"], c["weight"], c, p["full_rule_pct"], F.get("arbitrations"))
            att, assessed = F["attained"](e)
            if RANK[att] >= RANK[need]:
                continue
            sev = "high" if c["weight"] >= p["full_rule_pct"] else "medium"
            yield dict(key=f"D-02|{t}|{e}", dc=t, related=[e], severity=sev,
                       facts={"enabler": e, "contribution_pct": c["weight"], "target_required": rq["level"],
                              "start_threshold": need, "threshold_basis": basis, "enabler_attained": att,
                              "enabler_assessed": assessed},
                       message=f"{_label(F, t)} cannot start reliably toward {rq['level']} until "
                               f"{_label(F, e)} ({c['weight']} %) holds {need}; it holds {att}.")


def _d03(F, p):
    by_t = _enablers(F, p["threshold_pct"])
    critical = set(F["required"]) | {c["source"] for t in F["required"] for c in by_t.get(t, [])}
    seen = set()
    for h in F["hypotheses"]:
        if h.expected != "weak" or h.verdict != "unknown" or h.dc_anchor_id not in critical or h.dc_anchor_id in seen:
            continue
        seen.add(h.dc_anchor_id)
        role = "target" if h.dc_anchor_id in F["required"] else "enabler"
        yield dict(key=f"D-03|{h.dc_anchor_id}", dc=h.dc_anchor_id, related=[], severity="medium",
                   facts={"hypothesis_id": h.id, "pattern_id": h.pattern_id, "role": role},
                   message=f"{_label(F, h.dc_anchor_id)} is typically weak in this situation and nobody has "
                           f"checked it, although it is a {role} on the critical path.")


def _d04(F, p):
    for h in F["hypotheses"]:
        if h.verdict != "refuted" or not (h.evidence_document_id or (h.verdict_note or "").strip()):
            continue
        att, assessed = F["attained"](h.dc_anchor_id)
        if not assessed:
            continue
        rq = F["required"].get(h.dc_anchor_id, {}).get("level")
        claims_solid = h.expected == "weak"
        below = att == "absent" or (rq is not None and RANK[att] < RANK[rq])
        if (claims_solid and below) or (not claims_solid and RANK[att] >= 2 and not below):
            yield dict(key=f"D-04|{h.dc_anchor_id}|{h.id}", dc=h.dc_anchor_id, related=[], severity="medium",
                       facts={"hypothesis_id": h.id, "expected": h.expected, "verdict": "refuted",
                              "attained": att, "required": rq, "document_id": h.evidence_document_id,
                              "note": h.verdict_note},
                       message=f"The evidence says {_label(F, h.dc_anchor_id)} is "
                               f"{'solid' if claims_solid else 'weak'}; its levels say {att}.")


def _d05(F, p, db, project_id, today):
    if not any(o.due_date for _p, o in F["obligations"]):
        return
    plans = {x.re_node_id: x for x in db.query(REPlan).filter(REPlan.project_id == project_id)}
    effects = []
    for ef in db.query(REEffect).filter(REEffect.project_id == project_id, REEffect.superseded_at.is_(None)):
        plan = plans.get(ef.re_node_id)
        if plan is None or plan.lifecycle not in APPROVED:
            continue
        when = ef.effect_date or plan.forecast_end or plan.baseline_end
        effects.append((ef.dom_node_id, ef.to_level, when, ef.re_node_id))

    def lineage(dc):
        out, cur = [dc], F["nodes"].get(dc)
        while cur is not None and cur.parent_id:
            out.append(cur.parent_id)
            cur = F["nodes"].get(cur.parent_id)
        return set(out)

    for pat, o in F["obligations"]:
        if not o.due_date:
            continue
        for a in intake.obligation_anchors(o):
            att, _ = F["attained"](a)
            if RANK[att] >= RANK[o.required_level]:
                continue
            line = lineage(a)
            cover = [e for e in effects if e[0] in line and RANK.get(e[1], 0) >= RANK[o.required_level]
                     and e[2] is not None and e[2] <= o.due_date]
            if cover:
                continue
            soon = (o.due_date - today).days <= p["soon_days"]
            yield dict(key=f"D-05|{o.id}|{a}", dc=a, related=[], severity="critical" if soon else "high",
                       facts={"obligation_id": o.id, "obligation": o.obligation, "pattern": pat.name,
                              "due_date": o.due_date.isoformat(), "required": o.required_level, "attained": att},
                       message=f"'{o.obligation}' is due on {o.due_date.isoformat()}: no approved realization brings "
                               f"{_label(F, a)} to {o.required_level} by then.")


def _d06(F, p):
    for dc, r in F["res"]["dcs"].items():
        over = sorted(d for d, v in r["declared_vs"].items() if v == "over")
        if over and r["required"]:
            yield dict(key=f"D-06|{dc}", dc=dc, related=[], severity="low",
                       facts={"dimensions": over, "declared": {d: r["declared"].get(d) for d in over},
                              "profile": {d: r["profile"]["mins"].get(d) for d in over}, "required": r["required"]},
                       message=f"{_label(F, dc)}: the declared target on {', '.join(over)} goes beyond what "
                               f"{r['required']} needs.")


def _d07(F, p):
    relevant = set(F["required"]) | F["scope"] | {h.dc_anchor_id for h in F["hypotheses"]} | set(F["current"])
    g = nx.DiGraph()
    for c in F["contrib"]:
        if (c["weight"] or 0) >= p["threshold_pct"] and c["source"] in relevant and c["target"] in relevant:
            g.add_edge(c["source"], c["target"])

    def weak(dc):
        att, _ = F["attained"](dc)
        rq = F["required"].get(dc, {}).get("level")
        return RANK[att] < RANK[rq] if rq else RANK[att] <= 1

    for comp in nx.strongly_connected_components(g):
        if len(comp) < 2 or not all(weak(x) for x in comp):
            continue
        members = sorted(comp)
        yield dict(key="D-07|" + "|".join(members), dc=members[0], related=members[1:], severity="medium",
                   facts={"members": members, "attained": {m: F["attained"](m)[0] for m in members}},
                   message="These capabilities enable one another and are all weak: build them together, "
                           "in increments: " + ", ".join(_label(F, m) for m in members) + ".")


PLANNED = ("proposed", "approved", "in_delivery", "delivered", "effect_verified")


def _planned_effects(db, project_id) -> dict:
    """dom node -> [{re, to, when, start, end}] for the effects of planned realizations."""
    plans = {x.re_node_id: x for x in db.query(REPlan).filter(REPlan.project_id == project_id,
                                                              REPlan.lifecycle.in_(PLANNED))}
    by_dc: dict = {}
    for ef in db.query(REEffect).filter(REEffect.project_id == project_id, REEffect.superseded_at.is_(None)):
        plan = plans.get(ef.re_node_id)
        if plan is None:
            continue
        start = plan.forecast_start or plan.baseline_start
        end = plan.forecast_end or plan.baseline_end
        by_dc.setdefault(ef.dom_node_id, []).append(
            {"re": ef.re_node_id, "to": ef.to_level, "when": ef.effect_date or end, "start": start, "end": end})
    return by_dc


def _gates(F, p, db, project_id) -> dict:
    """target -> [(enabler, contribution %, relation)] for the relations that gate a start."""
    from packages.readiness.services import relations_service as rel
    gates: dict = {}
    for c in F["contrib"]:
        if (c["weight"] or 0) >= p["threshold_pct"] and c["source"] != c["target"]:
            gates.setdefault(c["target"], []).append((c["source"], c["weight"], c))
    for r in rel.effective(db, project_id):
        for up, down in rel.reliance(r):
            if up != down:
                gates.setdefault(down, []).append((up, 100, r))
    return gates


def _tunnel(F, p, t, t_start, aim, e, pct, row, effects, slack):
    """The D-08 finding for one (target, enabler) pair, or None."""
    need, basis = start_threshold(aim, pct, row, p["full_rule_pct"], F.get("arbitrations"))
    if basis not in ("project refinement", ARBITRATED) and RANK[need] >= RANK[aim]:
        return None                                     # the enabler stays one step ahead, never level
    if RANK[F["attained"](e)[0]] >= RANK[need]:
        return None                                     # already past the threshold: nothing to wait for
    e_eff = [x for x in effects(e) if x["when"]]
    reach = sorted(x["when"] for x in e_eff if RANK.get(x["to"], 0) >= RANK[need])
    ends = [x["end"] for x in e_eff if x["end"]]
    if not reach or not ends:
        return None
    th_date, e_done = reach[0], max(ends)
    if not (th_date < e_done and t_start >= e_done and t_start > th_date + slack):
        return None
    return need, basis, th_date, e_done


def _d08(F, p, db, project_id):
    """A target's realization starts after its enabler's realization ends, although an effect of the
    enabler reaches the start threshold earlier (by more than slack_days)."""
    from datetime import timedelta
    by_dc = _planned_effects(db, project_id)

    def effects(dc):
        out, cur = {dc}, F["nodes"].get(dc)
        while cur is not None and cur.parent_id:
            out.add(cur.parent_id)
            cur = F["nodes"].get(cur.parent_id)
        return [e for a in out for e in by_dc.get(a, [])]

    slack = timedelta(days=p["slack_days"])
    for t, enablers in _gates(F, p, db, project_id).items():
        t_eff = [e for e in effects(t) if e["start"]]
        if not t_eff:
            continue
        t_first = min(t_eff, key=lambda e: e["start"])
        t_start = t_first["start"]
        aim = t_first["to"] if t_first["to"] in RANK else LEVEL_OF[min(3, RANK[F["attained"](t)[0]] + 1)]
        for e, pct, row in enablers:
            hit = _tunnel(F, p, t, t_start, aim, e, pct, row, effects, slack)
            if hit is None:
                continue
            need, basis, th_date, e_done = hit
            yield dict(key=f"D-08|{t}|{e}", dc=t, related=[e], severity="medium",
                       facts={"target_start": t_start.isoformat(), "target_realization": t_first["re"],
                              "enabler": e, "start_threshold": need, "threshold_basis": basis,
                              "threshold_reached": th_date.isoformat(), "enabler_done": e_done.isoformat(),
                              "days_lost": (t_start - th_date).days},
                       message=f"{_label(F, t)} starts on {t_start.isoformat()}, after {_label(F, e)} is "
                               f"finished ({e_done.isoformat()}), although {_label(F, e)} reaches {need} on "
                               f"{th_date.isoformat()}: it could start {(t_start - th_date).days} days earlier.")


def _d09(F, p, db, project_id):
    """A capability required on a path from a business target of high impact still uses the generic readiness
    profile: suggest adapting it to the priorities of the Data Office (SPEC §6.2). A suggestion, never a change."""
    from packages.diagnosis.services import risk_service as rsk
    from packages.readiness.services import readiness_service as rsv
    project_rows, _taxonomy = rsv.profile_layers(db, project_id)
    exposure = rsk._exposure_impact(db, project_id)
    for dc, rq in F["required"].items():
        hit = exposure.get(dc)
        if not hit or hit[0] is None or hit[0] < p["min_impact"]:
            continue
        if (dc, rq["level"]) in project_rows:
            continue
        yield dict(key=f"D-09|{dc}|{rq['level']}", dc=dc, related=[], severity="low",
                   facts={"required": rq["level"], "path_impact": hit[0], "path": hit[1],
                          "profile": "generic"},
                   message=f"{_label(F, dc)} is required at {rq['level']} on a high-impact path "
                           f"({' → '.join(hit[1])}) but its readiness profile is still the generic one: adapt the "
                           "necessary and sufficient minimum per PPSD dimension to this programme.")


def run(db: Session, project_id: int, *, user_id=None, today: Optional[date] = None) -> DiagRun:
    today = today or date.today()
    rb = rules(db, project_id)
    F = _facts(db, project_id, today)
    prev_run = db.query(DiagRun).filter(DiagRun.project_id == project_id).order_by(DiagRun.id.desc()).first()
    prev = {f.key: f for f in db.query(DiagFinding).filter(DiagFinding.run_id == prev_run.id)} if prev_run else {}
    run_row = DiagRun(project_id=project_id, assessment_id=F["assessment"].id if F["assessment"] else None,
                      rules=json.dumps({k: r.version for k, r in rb.items() if r.enabled}), run_by=user_id)
    db.add(run_row)
    db.flush()
    gens = {"D-01": lambda p: _d01(F, p), "D-02": lambda p: _d02(F, p), "D-03": lambda p: _d03(F, p),
            "D-04": lambda p: _d04(F, p), "D-05": lambda p: _d05(F, p, db, project_id, today),
            "D-06": lambda p: _d06(F, p), "D-07": lambda p: _d07(F, p),
            "D-08": lambda p: _d08(F, p, db, project_id), "D-09": lambda p: _d09(F, p, db, project_id)}
    counts = {}
    for rid, rule in sorted(rb.items()):
        if not rule.enabled:
            continue
        for f in gens[rid](params_of(rule)):
            old = prev.get(f["key"])
            status, why, by, at = "open", None, None, None
            if old is not None and old.status == "dismissed":
                status, why, by, at = "dismissed", old.status_why, old.decided_by, old.decided_at
            elif old is not None and old.status == "addressed":
                why = "Came back after being marked addressed."
            db.add(DiagFinding(project_id=project_id, run_id=run_row.id, rule_id=rid, rule_version=rule.version,
                               key=f["key"][:300], dc_anchor_id=f["dc"], related=json.dumps(f["related"]),
                               facts=json.dumps(f["facts"], default=str), severity=rule.severity or f["severity"],
                               message=f["message"], status=status, status_why=why, decided_by=by, decided_at=at))
            counts[rid] = counts.get(rid, 0) + 1
    run_row.summary = json.dumps({"by_rule": counts, "total": sum(counts.values())})
    db.commit()
    return run_row


def latest_run(db: Session, project_id: int) -> Optional[DiagRun]:
    return db.query(DiagRun).filter(DiagRun.project_id == project_id).order_by(DiagRun.id.desc()).first()


SEV_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3}


def findings(db: Session, run_id: int) -> list:
    rows = db.query(DiagFinding).filter(DiagFinding.run_id == run_id).all()
    return sorted(rows, key=lambda f: (f.status != "open", SEV_ORDER.get(f.severity, 9), f.rule_id, f.dc_anchor_id or ""))


def decide(db: Session, project_id: int, finding_id, status: str, why: str = "", user_id=None) -> DiagFinding:
    f = db.query(DiagFinding).filter_by(id=int(finding_id), project_id=project_id).first()
    if f is None:
        raise ValueError("Finding not found.")
    if status not in ("open", "addressed", "dismissed"):
        raise ValueError("Invalid status.")
    if status == "dismissed" and not (why or "").strip():
        raise ValueError("Say why the finding is dismissed.")
    f.status, f.status_why = status, (why or "").strip() or None
    f.decided_by, f.decided_at = (user_id, utcnow()) if status != "open" else (None, None)
    db.commit()
    return f


# ── start arbitrations (author decision, 30 Nov 2026) ────────────────────────

def arbitrations(db: Session, project_id: int) -> dict:
    """Current arbitrations: (enabler, target, for_level) -> {min_level, why, id, decided_at}."""
    from core.models import DiagStartArbitration
    out = {}
    for a in (db.query(DiagStartArbitration)
              .filter(DiagStartArbitration.project_id == project_id, DiagStartArbitration.superseded_at.is_(None))
              .order_by(DiagStartArbitration.id)):
        out[(a.enabler_dc, a.target_dc, a.for_level)] = {"id": a.id, "min_level": a.min_level, "why": a.why,
                                                          "perimeter": a.perimeter,
                                                          "decided_at": a.decided_at, "decided_by": a.decided_by}
    return out


def arbitrate(db: Session, project_id: int, *, enabler: str, target: str, for_level: str,
              min_level: Optional[str], why: str, user_id=None, perimeter: Optional[str] = None):
    """Record the analyst's arbitration of one start condition; the previous one is superseded, not erased."""
    from core.models import DiagStartArbitration
    from core.timeutil import utcnow
    why = (why or "").strip()
    if not why:
        raise ValueError("Say why this start condition is necessary, sufficient or not necessary.")
    if for_level not in ("basic", "on_par", "leading"):
        raise ValueError("The step is the increment toward basic, on par or leading.")
    min_level = (min_level or "").strip() or None
    if min_level is not None and min_level not in ("basic", "on_par", "leading"):
        raise ValueError("The enabler level is basic, on par or leading (or not necessary).")
    if not enabler or not target or enabler == target:
        raise ValueError("Choose two different capabilities.")
    perimeter = (perimeter or "").strip()[:200] or None
    if perimeter and not min_level:
        raise ValueError("On a perimeter, say which level the enabler holds there.")
    for dc in (enabler, target):
        if db.get(DOMNode, dc) is None:
            raise ValueError("Unknown data capability.")
    now = utcnow()
    for old in db.query(DiagStartArbitration).filter(
            DiagStartArbitration.project_id == project_id, DiagStartArbitration.enabler_dc == enabler,
            DiagStartArbitration.target_dc == target, DiagStartArbitration.for_level == for_level,
            DiagStartArbitration.superseded_at.is_(None)):
        old.superseded_at = now
    row = DiagStartArbitration(project_id=project_id, enabler_dc=enabler, target_dc=target, for_level=for_level,
                               min_level=min_level, perimeter=perimeter, why=why[:2000], decided_by=user_id,
                               decided_at=now)
    db.add(row)
    db.commit()
    return row


def revoke_arbitration(db: Session, project_id: int, arbitration_id: int) -> bool:
    """Back to the engine's reading for that step (the row is kept, superseded)."""
    from core.models import DiagStartArbitration
    from core.timeutil import utcnow
    row = db.query(DiagStartArbitration).filter(DiagStartArbitration.id == arbitration_id,
                                                DiagStartArbitration.project_id == project_id).first()
    if row is None:
        raise LookupError("Arbitration not found.")
    if row.superseded_at is None:
        row.superseded_at = utcnow()
        db.commit()
    return True


def arbitration_list(db: Session, project_id: int) -> list:
    from core.models import DiagStartArbitration
    rows = (db.query(DiagStartArbitration).filter(DiagStartArbitration.project_id == project_id)
            .order_by(DiagStartArbitration.id.desc()).limit(200).all())
    return rows


# ── guided path (usability, 30 Nov 2026) ─────────────────────────────────────

def progress(db: Session, project_id: int) -> list:
    """The steps of the diagnosis, each with done / not done and the page that does it; the first step not done is
    the next one. Read only, cheap: counts, no computation."""
    from core.models import (DiagAssessment, DiagPattern, DiagRisk, DiagRun, DiagSequence)
    has = lambda model: db.query(model.id).filter(model.project_id == project_id).first() is not None  # noqa: E731
    seq = (db.query(DiagSequence).filter(DiagSequence.project_id == project_id)
           .order_by(DiagSequence.id.desc()).first())
    proposed = bool(seq and safe_json_field(seq.summary, default={}).get("proposal"))
    steps = [
        ("catalogue", "Describe the patterns", "/catalogue", has(DiagPattern)),
        ("assessment", "Select and check them", "/assessment", has(DiagAssessment)),
        ("findings", "Run the diagnosis", "", has(DiagRun)),
        ("risks", "Score the risks", "/risks", has(DiagRisk)),
        ("sequence", "Sequence and arbitrate", "/sequence", seq is not None),
        ("trajectory", "Review the trajectory", "/trajectory", seq is not None),
        ("proposal", "Propose the realizations", "/sequence", proposed),
    ]
    out, nxt = [], None
    for key, title, path, done in steps:
        if not done and nxt is None:
            nxt = key
        out.append({"key": key, "title": title, "path": path, "done": done, "next": False})
    for st in out:
        st["next"] = st["key"] == nxt
    return out

