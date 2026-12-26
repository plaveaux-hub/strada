"""
risk_service — X-5: risk scale and risk register, 5 × 5 probability × impact (SPEC §8).

Arithmetic, not AI: every number has a visible formula and its components are stored with the risk.

    P = clamp(1, 5, P_gap + P_dependency + P_pattern − P_evidence)
        P_gap        levels missing (attained vs required): 1 → 2, 2 → 3, 3 → 4 (0 → 1)
        P_dependency +1 if an enabler contributing ≥ the full-rule % is below its start threshold
        P_pattern    +1 if a typically weak hypothesis on the anchor is confirmed or unknown
        P_evidence   +1 if the levels are backed by evidence within the evidence window
                     (a verified realization effect, or a hypothesis decided with a document)
    I = max(I_exposure, I_nature)
        I_exposure   highest exposed path BT → CC → BP → DC, a path being as strong as its weakest
                     IMP / ICT impact (critical 5 … no value 1); not a sum
        I_nature     floor: regulatory with a due date 4, regulatory 3, others none
    Score = P × I, banded by the project scale (default 1–4 low, 5–9 medium, 10–16 high, 20–25 critical).

A risk is generated for each open finding of severity high or critical (key = finding key), or entered by
the analyst. Regeneration refreshes the computed values and keeps the override, owner, status and links.
The override sets P or I with a mandatory why; the computed value stays beside it. Acceptance goes through
the existing RiskAcceptance, which a risk references. A risk on an enabler is listed as inherited on the
capabilities that rely on it; inherited risks are never added to a total.

Nothing here accepts a risk, changes a level or approves a realization.
"""
from __future__ import annotations

import json
from datetime import date, timedelta
from typing import Optional

from sqlalchemy.orm import Session

from core.models import (
    RISK_NATURES, RISK_STATUSES, DiagFinding, DiagHypothesis, DiagRisk, DiagRiskScale, ProjectEdge,
    ProjectNode, REEffect,
)
from core.models.readiness import RiskAcceptance
from core.timeutil import utcnow
from packages.diagnosis.services import diagnosis_service as dsv
from core.ai_json import safe_json_field

RANK = dsv.RANK
IMPACT_SCORE = {"critical": 5, "highly_significant": 4, "significant": 3, "some_value": 2, "no_value": 1}
DEFAULT_SCALE = {"bands": [[1, 4, "low"], [5, 9, "medium"], [10, 16, "high"], [20, 25, "critical"]],
                 "appetite": 10, "evidence_window_months": 12}
NATURE_FLOOR = {"regulatory_due": 4, "regulatory": 3}


# ── scale ────────────────────────────────────────────────────────────────────

def scale(db: Session, project_id: int) -> dict:
    row = (db.query(DiagRiskScale).filter(DiagRiskScale.project_id == project_id,
                                          DiagRiskScale.superseded_at.is_(None))
           .order_by(DiagRiskScale.version.desc()).first())
    params = {**DEFAULT_SCALE, **(safe_json_field(row.params, default={}) if row else {})}
    return {"params": params, "version": row.version if row else 0, "why": row.why if row else None, "row": row}


def scale_history(db: Session, project_id: int) -> list:
    return (db.query(DiagRiskScale).filter(DiagRiskScale.project_id == project_id)
            .order_by(DiagRiskScale.version.desc()).all())


def _check_bands(bands) -> list:
    out = []
    for b in bands:
        lo, hi, name = int(b[0]), int(b[1]), str(b[2]).strip()
        if not (1 <= lo <= hi <= 25) or not name:
            raise ValueError("Each band needs 1 ≤ from ≤ to ≤ 25 and a name.")
        out.append([lo, hi, name])
    out.sort()
    for a, b in zip(out, out[1:]):
        if b[0] <= a[1]:
            raise ValueError("Bands must not overlap.")
    return out


def update_scale(db: Session, project_id: int, *, appetite: int, evidence_window_months: int,
                 bands: Optional[list] = None, why: str, user_id=None) -> DiagRiskScale:
    """A change is a new version with its why (admin only, checked by the route)."""
    why = (why or "").strip()
    if not why:
        raise ValueError("Say why the risk scale changes.")
    if not 1 <= int(appetite) <= 25:
        raise ValueError("The appetite threshold is a score between 1 and 25.")
    if not 1 <= int(evidence_window_months) <= 120:
        raise ValueError("The evidence window is between 1 and 120 months.")
    cur = scale(db, project_id)
    params = {"bands": _check_bands(bands) if bands else cur["params"]["bands"], "appetite": int(appetite),
              "evidence_window_months": int(evidence_window_months)}
    if cur["row"] is not None:
        cur["row"].superseded_at = utcnow()
    row = DiagRiskScale(project_id=project_id, version=cur["version"] + 1, params=json.dumps(params), why=why,
                        created_by=user_id)
    db.add(row)
    db.commit()
    return row


def band(score: int, params: dict) -> str:
    for lo, hi, name in params["bands"]:
        if lo <= score <= hi:
            return name
    # a score between two bands (e.g. 17-19 with the default) takes the band below
    below = [b for b in params["bands"] if b[1] < score]
    return below[-1][2] if below else params["bands"][0][2]


# ── components ───────────────────────────────────────────────────────────────

def _exposure_impact(db: Session, project_id: int) -> dict:
    """dc -> (I_exposure, path names) — the highest path, a path being as strong as its weakest link."""
    nodes = {str(n.id): n for n in db.query(ProjectNode).filter(ProjectNode.project_id == project_id)}
    into: dict = {}           # node id -> [(source node id, score)]
    dc_in: dict = {}
    for e in db.query(ProjectEdge).filter(ProjectEdge.project_id == project_id,
                                          ProjectEdge.matrix_type.in_(("IMP", "ICT"))):
        if e.source_type != "project_node" or e.source_id not in nodes:
            continue
        sc = IMPACT_SCORE.get(e.impact or "")
        if sc is None:
            continue
        if e.target_type == "dom_node":
            if nodes[e.source_id].level == "business_process":
                dc_in.setdefault(e.target_id, []).append((e.source_id, sc))
        elif e.target_id in nodes:
            into.setdefault(e.target_id, []).append((e.source_id, sc))

    def best(nid: str, seen=()) -> tuple:
        n = nodes[nid]
        if n.level == "business_target":
            return 5, [n.name]
        ups = [(s, sc) for s, sc in into.get(nid, []) if s not in seen]
        if not ups:
            return None, [n.name]
        cands = []
        for s, sc in ups:
            v, path = best(s, seen + (nid,))
            if v is not None:
                cands.append((min(v, sc), path + [n.name]))
        return max(cands) if cands else (None, [n.name])

    out = {}
    for dc, edges in dc_in.items():
        cands = []
        for bp, sc in edges:
            v, path = best(bp)
            cands.append((min(sc, v) if v is not None else sc, path))
        out[dc] = max(cands)
    return out


def components(db: Session, project_id: int, F: dict, dc: Optional[str], *, nature: str,
               due_date: Optional[date], params: dict, findings: list, today: date,
               exposure: Optional[dict] = None) -> dict:
    p_gap = 1
    missing = 0
    if dc and dc in F["required"]:
        att, _ = F["attained"](dc)
        missing = max(0, RANK[F["required"][dc]["level"]] - RANK[att])
        p_gap = {0: 1, 1: 2, 2: 3}.get(missing, 4)
    full = dsv.params_of(dsv.rules(db, project_id)["D-02"])["full_rule_pct"]
    deps = [f for f in findings if f.rule_id == "D-02" and f.dc_anchor_id == dc and f.status == "open"
            and (safe_json_field(f.facts, default={}).get("contribution_pct") or 0) >= full]
    p_dep = 1 if deps else 0
    weak = [h for h in F["hypotheses"] if h.dc_anchor_id == dc and h.expected == "weak"
            and h.verdict in ("confirmed", "unknown")]
    p_pat = 1 if weak else 0
    since = today - timedelta(days=int(params["evidence_window_months"]) * 30)
    evidence = []
    if dc:
        for ef in db.query(REEffect).filter(REEffect.project_id == project_id, REEffect.dom_node_id == dc,
                                            REEffect.verified_at.isnot(None)):
            if ef.verified_at.date() >= since:
                evidence.append(f"verified effect #{ef.id} ({ef.verified_at.date().isoformat()})")
        for h in db.query(DiagHypothesis).filter(DiagHypothesis.project_id == project_id,
                                                 DiagHypothesis.dc_anchor_id == dc,
                                                 DiagHypothesis.evidence_document_id.isnot(None),
                                                 DiagHypothesis.decided_at.isnot(None)):
            if h.decided_at.date() >= since:
                evidence.append(f"hypothesis #{h.id} decided with document #{h.evidence_document_id}")
    p_ev = 1 if evidence else 0
    P = max(1, min(5, p_gap + p_dep + p_pat - p_ev))

    exposure = exposure if exposure is not None else _exposure_impact(db, project_id)
    i_exp, path = exposure.get(dc, (1, [])) if dc else (1, [])
    floor_key = "regulatory_due" if nature == "regulatory" and due_date else nature
    i_nat = NATURE_FLOOR.get(floor_key, 1)
    I = max(i_exp, i_nat)
    return {"P": P, "I": I,
            "P_gap": p_gap, "levels_missing": missing, "P_dependency": p_dep,
            "dependency_findings": [f.key for f in deps], "P_pattern": p_pat,
            "weak_hypotheses": [h.id for h in weak], "P_evidence": p_ev, "evidence": evidence,
            "evidence_since": since.isoformat(), "I_exposure": i_exp, "exposure_path": path, "I_nature": i_nat,
            "formula": f"P = clamp(1, 5, {p_gap} + {p_dep} + {p_pat} − {p_ev}) = {P}; "
                       f"I = max({i_exp}, {i_nat}) = {I}; score = {P * I}"}


def _nature_of(f: DiagFinding, facts: dict, F: dict) -> tuple:
    """A finding rooted in an obligation is regulatory; its due date is the obligation's."""
    if f.rule_id == "D-05":
        return "regulatory", facts.get("due_date")
    rq = F["required"].get(f.dc_anchor_id) if f.dc_anchor_id else None
    if facts.get("required_from") == "obligation" or (rq and rq.get("from") == "obligation"):
        oid = rq.get("obligation_id") if rq else None
        due = next((o.due_date for _p, o in F["obligations"] if o.id == oid and o.due_date), None)
        return "regulatory", due.isoformat() if due else None
    return "operational", None


# ── register ─────────────────────────────────────────────────────────────────

def generate(db: Session, project_id: int, *, user_id=None, today: Optional[date] = None) -> dict:
    """Create or refresh a risk for each open high or critical finding of the latest run; recompute the
    others. Overrides, owner, status and links are kept."""
    today = today or date.today()
    run = dsv.latest_run(db, project_id)
    if run is None:
        raise ValueError("Run the diagnosis first.")
    findings = dsv.findings(db, run.id)
    F = dsv._facts(db, project_id, today)
    params = scale(db, project_id)["params"]
    exposure = _exposure_impact(db, project_id)
    existing = {r.key: r for r in db.query(DiagRisk).filter(DiagRisk.project_id == project_id,
                                                            DiagRisk.key.isnot(None))}
    created = refreshed = 0
    for f in findings:
        if f.status != "open" or f.severity not in ("high", "critical"):
            continue
        facts = safe_json_field(f.facts, default={})
        nature, due = _nature_of(f, facts, F)
        due_d = date.fromisoformat(due) if isinstance(due, str) and due else None
        c = components(db, project_id, F, f.dc_anchor_id, nature=nature, due_date=due_d, params=params,
                       findings=findings, today=today, exposure=exposure)
        r = existing.get(f.key)
        if r is None:
            r = DiagRisk(project_id=project_id, key=f.key, statement=f.message, nature=nature, due_date=due_d,
                         dc_anchor_id=f.dc_anchor_id, created_by=user_id)
            db.add(r)
            created += 1
        else:
            refreshed += 1
            r.statement = f.message
        r.finding_id = f.id
        r.probability, r.impact, r.components = c["P"], c["I"], json.dumps(c)
    for r in existing.values():                       # keep manual and stale ones current too
        if r.finding_id is None or r.key not in {f.key for f in findings}:
            c = components(db, project_id, F, r.dc_anchor_id, nature=r.nature, due_date=r.due_date,
                           params=params, findings=findings, today=today, exposure=exposure)
            r.probability, r.impact, r.components = c["P"], c["I"], json.dumps(c)
    db.commit()
    return {"created": created, "refreshed": refreshed}


def add_manual(db: Session, project_id: int, *, statement: str, nature: str, dc_anchor_id: Optional[str],
               due_date: Optional[date] = None, user_id=None, today: Optional[date] = None) -> DiagRisk:
    statement = (statement or "").strip()
    if not statement:
        raise ValueError("State the risk.")
    if nature not in RISK_NATURES:
        raise ValueError("Unknown nature.")
    if dc_anchor_id and dc_anchor_id not in dsv._facts(db, project_id, today or date.today())["nodes"]:
        raise ValueError("Unknown capability.")
    today = today or date.today()
    run = dsv.latest_run(db, project_id)
    c = components(db, project_id, dsv._facts(db, project_id, today), dc_anchor_id or None, nature=nature,
                   due_date=due_date, params=scale(db, project_id)["params"],
                   findings=dsv.findings(db, run.id) if run else [], today=today)
    r = DiagRisk(project_id=project_id, statement=statement, nature=nature, due_date=due_date,
                 dc_anchor_id=dc_anchor_id or None, probability=c["P"], impact=c["I"], components=json.dumps(c),
                 created_by=user_id)
    db.add(r)
    db.commit()
    return r


def _risk(db, project_id, risk_id) -> DiagRisk:
    r = db.get(DiagRisk, risk_id)
    if r is None or r.project_id != project_id:
        raise LookupError("Risk not found")
    return r


def override(db: Session, project_id: int, risk_id: int, *, probability: Optional[int], impact: Optional[int],
             why: str) -> DiagRisk:
    r = _risk(db, project_id, risk_id)
    for v in (probability, impact):
        if v is not None and not 1 <= int(v) <= 5:
            raise ValueError("Probability and impact are between 1 and 5.")
    if (probability is not None or impact is not None) and not (why or "").strip():
        raise ValueError("An override needs a why.")
    r.probability_override = int(probability) if probability is not None else None
    r.impact_override = int(impact) if impact is not None else None
    overridden = probability is not None or impact is not None
    r.override_why = (why or "").strip() if overridden else None
    db.commit()
    return r


def update(db: Session, project_id: int, risk_id: int, *, status: Optional[str] = None,
           owner_id: Optional[int] = None, acceptance_id: Optional[int] = None,
           decision_case_id: Optional[int] = None) -> DiagRisk:
    r = _risk(db, project_id, risk_id)
    if status is not None:
        if status not in RISK_STATUSES:
            raise ValueError("Unknown status.")
        if status == "accepted" and not (acceptance_id or r.acceptance_id):
            raise ValueError("An accepted risk points to a risk acceptance: record it on the readiness page first.")
        r.status = status
    if acceptance_id is not None:
        if acceptance_id:
            acc = db.get(RiskAcceptance, acceptance_id)
            if acc is None or acc.project_id != project_id:
                raise ValueError("Unknown risk acceptance.")
            r.acceptance_id = acc.id
            if r.status == "open":
                r.status = "accepted"
        else:
            r.acceptance_id = None
    if owner_id is not None:
        r.owner_id = owner_id or None
    if decision_case_id is not None:
        r.decision_case_id = decision_case_id or None
    db.commit()
    return r


def effective(r: DiagRisk) -> tuple:
    P = r.probability_override or r.probability
    I = r.impact_override or r.impact
    return P, I, P * I


def register(db: Session, project_id: int) -> dict:
    """Rows for the page: own risks with their band, plus the risks inherited through reliance."""
    from packages.readiness.services import relations_service as rel
    params = scale(db, project_id)["params"]
    rows = (db.query(DiagRisk).filter(DiagRisk.project_id == project_id)
            .order_by(DiagRisk.created_at.desc(), DiagRisk.id.desc()).all())
    down: dict = {}
    for x in rel.effective(db, project_id):
        for a, b in rel.reliance(x):
            down.setdefault(a, set()).add(b)
    items, inherited = [], {}
    for r in rows:
        P, I, score = effective(r)
        it = {"r": r, "P": P, "I": I, "score": score, "band": band(score, params),
              "above_appetite": score >= params["appetite"] and r.status == "open",
              "c": safe_json_field(r.components, default={})}
        items.append(it)
        if r.dc_anchor_id and r.status in ("open", "accepted"):
            for t in sorted(down.get(r.dc_anchor_id, ())):
                inherited.setdefault(t, []).append(it)
    total = sum(it["score"] for it in items if it["r"].status == "open")
    grid = [[0] * 5 for _ in range(5)]
    for it in items:
        if it["r"].status == "open":
            grid[5 - it["I"]][it["P"] - 1] += 1
    return {"items": items, "inherited": inherited, "params": params, "total_open": total, "grid": grid,
            "acceptances": db.query(RiskAcceptance).filter(RiskAcceptance.project_id == project_id,
                                                          RiskAcceptance.status == "active").all()}
