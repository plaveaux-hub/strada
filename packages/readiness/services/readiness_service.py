"""
DC readiness and accepted risk (F-06, SPEC-dc-readiness.md).

Readiness of a DC = the highest level (Basic < On Par < Leading) whose PPSD profile is held by its
current levels. A profile gives, per dimension, the necessary and sufficient minimum: one dimension
below its minimum blocks the level, there is no compensation, and going beyond adds nothing.
Profiles come in layers: project refinement > taxonomy default (OWL, backlog C-08) > generic profile
(every dimension at least the level).

Required readiness = the most demanding ``target_level`` of the BP → DC links whose BP serves at least
one CC (the expectation of the Critical Capabilities, read where the DC is used).

A DC below its required readiness may still be used: its risk is then covered by a valid acceptance
(``RiskAcceptance``), or uncovered. The risk of a DC used under accepted (or uncovered) risk is
inherited by the DCs that rely on it (DC-DC relations in force: precedence, flow, governance);
a downstream DC covers it only with an acceptance that says so (``covers_inherited``).

Everything here is computed, never stored: the state follows the levels, the links and the
acceptances as they are today.
"""
from __future__ import annotations
from core.timeutil import utcnow

import json
from datetime import date, datetime
from typing import Optional

from sqlalchemy.orm import Session

from core.models import (
    DCStateIndicator, DOMNode, ProjectEdge, ProjectNode, ReadinessProfile, RiskAcceptance,
    RISK_NATURES, READINESS_LEVELS, PROFILE_MIN_LEVELS, Stakeholder,
)

PPSD = ("people", "process", "system", "data")
RANK = {"absent": 0, "basic": 1, "on_par": 2, "leading": 3}
LEVEL_OF = {v: k for k, v in RANK.items()}
BT, CC, BP = "business_target", "critical_capability", "business_process"


# ── pure part ────────────────────────────────────────────────────────────────

def profile_for(dc: str, level: str, project_rows: dict, taxonomy: dict) -> dict:
    """{"mins": {dim: level|None}, "source": project|taxonomy|generic, "why": str}"""
    if (dc, level) in project_rows:
        return project_rows[(dc, level)]
    if (dc, level) in taxonomy:
        return taxonomy[(dc, level)]
    return {"mins": {d: level for d in PPSD}, "source": "generic", "why": ""}


def holds(current: dict, mins: dict) -> bool:
    return all(RANK.get(current.get(d) or "absent", 0) >= RANK[m] for d, m in mins.items() if m)


def gap_against(current: dict, mins: dict) -> dict:
    return {d: [current.get(d) or "absent", m] for d, m in mins.items()
            if m and RANK.get(current.get(d) or "absent", 0) < RANK[m]}


def attained(dc: str, current: dict, project_rows: dict, taxonomy: dict) -> str:
    best = "absent"
    for level in READINESS_LEVELS:
        if holds(current, profile_for(dc, level, project_rows, taxonomy)["mins"]):
            best = level
    return best


def is_valid(acc, today: date) -> bool:
    return acc.status == "active" and acc.accepted_on <= today <= acc.valid_until


# ── loading ──────────────────────────────────────────────────────────────────

def profile_layers(db: Session, project_id: int) -> tuple:
    from core.taxonomy_prerequisites import default_readiness_profiles
    taxonomy = {(p["dc"], p["level"]): {"mins": dict(p["mins"]), "source": "taxonomy", "why": p["why"]}
                for p in default_readiness_profiles()}
    project = {}
    for r in db.query(ReadinessProfile).filter(ReadinessProfile.project_id == project_id).all():
        project[(r.dc_anchor_id, r.level)] = {
            "mins": {"people": r.min_people, "process": r.min_process, "system": r.min_system, "data": r.min_data},
            "source": "project", "why": r.why, "row": r}
    return project, taxonomy


def _structure(db: Session, project_id: int) -> dict:
    nodes = {str(n.id): n for n in db.query(ProjectNode).filter(
        ProjectNode.project_id == project_id, ProjectNode.level.in_((BT, CC, BP))).all()}
    ccs_of_bp, bts_of_cc, cc_targets_of_bp, bp_dc = {}, {}, {}, {}
    for e in db.query(ProjectEdge).filter(ProjectEdge.project_id == project_id,
                                          ProjectEdge.matrix_type.in_(("IMP", "ICT"))).all():
        src = nodes.get(e.source_id) if e.source_type == "project_node" else None
        if src is None:
            continue
        if e.target_type == "dom_node" and src.level == BP:
            bp_dc.setdefault(e.target_id, []).append(e)
            continue
        tgt = nodes.get(e.target_id) if e.target_type == "project_node" else None
        if tgt is None:
            continue
        if src.level == CC and tgt.level == BP:
            ccs_of_bp.setdefault(e.target_id, []).append(src)
            if e.target_level in READINESS_LEVELS:          # "absent" / "na" express no expectation
                cc_targets_of_bp.setdefault(e.target_id, []).append(RANK[e.target_level])
        elif src.level == BT and tgt.level == CC:
            bts_of_cc.setdefault(e.target_id, []).append(src)
    return {"nodes": nodes, "ccs_of_bp": ccs_of_bp, "bts_of_cc": bts_of_cc,
            "cc_targets_of_bp": cc_targets_of_bp, "bp_dc": bp_dc}


def _dependency_graph(db: Session, project_id: int) -> tuple:
    """(upstream, downstream, readiness conditions) over the DC-DC relations in force for the
    project, following who relies on whom (relations_service.reliance)."""
    from packages.readiness.services.relations_service import conditions, effective, reliance
    rels = effective(db, project_id)
    up, down = {}, {}
    for r in rels:
        for a, b in reliance(r):
            up.setdefault(b, set()).add(a)
            down.setdefault(a, set()).add(b)
    return up, down, conditions(rels)


# ── the computation ──────────────────────────────────────────────────────────

def _levels(db: Session, project_id: int) -> tuple:
    """({unit key: {component: current}}, {unit key: {component: commitment}}) — anchors under their id, natives
    under ``n:<id>`` (V75-7)."""
    from packages.dc_dashboard.services.unit_service import indicator_key
    current, declared = {}, {}
    for ind in db.query(DCStateIndicator).filter(DCStateIndicator.project_id == project_id,
                                                 DCStateIndicator.dimension == "ppsd").all():
        if ind.ppsd_sub not in PPSD:
            continue
        key = indicator_key(ind)
        if ind.current_level in RANK:
            current.setdefault(key, {})[ind.ppsd_sub] = ind.current_level
        if ind.commitment_level in RANK:
            declared.setdefault(key, {})[ind.ppsd_sub] = ind.commitment_level
    return current, declared


def _members(nba: dict) -> tuple:
    """(members, natives) — members(anchor) = its natives' keys when it has natives, else [anchor] (V75-7: each
    native is its own unit); natives = {native key: {"native", "anchors"}}."""
    from packages.dc_dashboard.services.unit_service import native_key
    natives: dict = {}
    for anchor, lst in nba.items():
        for n in lst:
            natives.setdefault(native_key(n.id), {"native": n, "anchors": []})["anchors"].append(anchor)

    def members(dc: str) -> list:
        return [native_key(n.id) for n in nba[dc]] if dc in nba else [dc]
    return members, natives


def _cap_by_conditions(att_of: dict, conds: list, members) -> dict:
    """Readiness conditions of precedence relations: B cannot be ready at k unless A holds j. Relations are
    between anchors; an anchor with natives is held only when each of its natives holds j (each native is a part
    of what the dependent relies on), and each native of a dependent anchor is capped on its own. Caps only go
    down, so the fixpoint terminates (cycles included)."""
    held_by: dict = {}
    changed = True
    while changed:
        changed = False
        for dep, src, k, j in conds:
            if not any(RANK[att_of.get(m, "absent")] < RANK[j] for m in members(src)):
                continue
            for m in members(dep):
                if m in att_of and RANK[att_of[m]] >= RANK[k]:
                    att_of[m] = LEVEL_OF[RANK[k] - 1]
                    held_by.setdefault(m, []).append({"by": src, "for_level": k, "min": j})
                    changed = True
    return held_by


def _requirement(st: dict, anchors: list) -> tuple:
    """(required rank or None, the anchor that sets it, sources, overdemand) from the BP → DC links of the anchors."""
    sources, overdemand = [], []
    req_rank, req_dc = None, anchors[0]
    for dc in anchors:
        for e in st["bp_dc"].get(dc, []):
            ccs = st["ccs_of_bp"].get(e.source_id, [])
            if e.target_level not in READINESS_LEVELS or not ccs:
                continue
            r = RANK[e.target_level]
            if req_rank is None or r > req_rank:
                req_rank, req_dc = r, dc
            bp = st["nodes"][e.source_id]
            sources.append({"bp": bp, "ccs": ccs, "level": e.target_level, "edge_id": e.id})
            cc_t = st["cc_targets_of_bp"].get(e.source_id)
            if cc_t and r > max(cc_t):
                overdemand.append({"bp": bp, "level": e.target_level, "cc_level": LEVEL_OF[max(cc_t)]})
    return req_rank, req_dc, sources, overdemand


def _declared_vs(decl: dict, req_profile: Optional[dict]) -> dict:
    out = {}
    if not req_profile:
        return out
    for d in PPSD:
        m, v = req_profile["mins"].get(d), decl.get(d)
        if v and m:
            out[d] = "over" if RANK[v] > RANK[m] else "under" if RANK[v] < RANK[m] else "fit"
        elif v and not m:
            out[d] = "over" if RANK[v] > 0 else "fit"
    return out


def _entry(key: str, anchors: list, C: dict) -> dict:
    """One readiness row: an anchor (``anchors == [key]``) or a native (V75-7), which takes the requirement,
    exposure, relations and acceptances of its anchor(s) and is assessed on its own levels."""
    today, st = C["today"], C["st"]
    cur, att = C["cur_of"].get(key, {}), C["att_of"].get(key, "absent")
    req_rank, req_dc, sources, overdemand = _requirement(st, anchors)
    required = LEVEL_OF[req_rank] if req_rank else None
    req_profile = profile_for(req_dc, required, C["project_rows"], C["taxonomy"]) if required else None
    decl = C["declared"].get(key, {})
    ccs = {c.id: c for s_ in sources for c in s_["ccs"]}
    bts = {b.id: b for c in ccs.values() for b in st["bts_of_cc"].get(str(c.id), [])}
    accs = [a for dc in anchors for a in C["accs_of"].get(dc, [])]
    valid = [a for a in accs if is_valid(a, today)]
    expired = [a for a in accs if a.status == "active" and a.valid_until < today]
    if required is None:
        own = "no_requirement"
    elif RANK[att] >= req_rank:
        own = "ready"
    elif valid:
        own = "accepted"
    else:
        own = "uncovered"
    down = sorted({d for dc in anchors for d in C["down"].get(dc, ())})
    up = sorted({u for dc in anchors for u in C["up"].get(dc, ())})
    return {"dc": key, "label": C["labels"].get(key, key), "current": cur, "levels_from": C["from_of"].get(key),
            "held_by": C["held_by"].get(key, []), "declared": decl, "attained": att,
            "required": required, "profile": req_profile, "profile_dc": req_dc,
            "gap": gap_against(cur, req_profile["mins"]) if req_profile else {}, "sources": sources,
            "overdemand": overdemand, "declared_vs": _declared_vs(decl, req_profile),
            "exposure": {"cc": sorted(ccs.values(), key=lambda n: n.name),
                         "bp": sorted({s_["bp"].id: s_["bp"] for s_ in sources}.values(), key=lambda n: n.name),
                         "bt": sorted(bts.values(), key=lambda n: n.name)},
            "own": own, "valid": valid, "expired": expired, "acceptances": accs,
            "downstream": down, "upstream": up, "inherited": [], "status": own,
            "native": key not in anchors, "anchor": anchors[0], "anchors": anchors, "natives": []}


def _inherit(out: dict, members) -> None:
    """Inherited risk: a unit used under accepted or uncovered risk transmits it downstream, through the units
    that are in use (have a requirement). Relations are read between anchors and applied to their members.
    Fixpoint, so cycles terminate."""
    def ups(r):
        return {m for u in r["upstream"] for m in members(u)}
    carrier = {k for k, r in out.items() if r["own"] in ("accepted", "uncovered")}
    changed = True
    while changed:
        changed = False
        for k, r in out.items():
            if r["required"] is None or k in carrier or r["own"] == "natives":
                continue
            if ups(r) & carrier:
                carrier.add(k)
                changed = True
    for k, r in out.items():
        if r["required"] is None or r["own"] == "natives":
            continue
        r["inherited"] = sorted(ups(r) & carrier)
        if not r["inherited"]:
            continue
        covered = any(a.covers_inherited for a in r["valid"])
        if r["own"] == "uncovered" or not covered:
            r["status"] = "uncovered"
        elif r["own"] in ("ready", "accepted"):
            r["status"] = "accepted"


def compute(db: Session, project_id: int, today: Optional[date] = None) -> dict:
    """Readiness of every analysis unit (V75-7, SPEC-native-dc-review §6): an anchor without natives as before;
    an anchor with natives keeps a row (status "natives": its natives are listed, it has no level of its own) and
    each of its natives gets its own row under ``n:<id>``."""
    from packages.dc_dashboard.services.unit_service import natives_by_anchor
    today = today or date.today()
    project_rows, taxonomy = profile_layers(db, project_id)
    st = _structure(db, project_id)
    current, declared = _levels(db, project_id)
    accs_of: dict = {}
    for a in (db.query(RiskAcceptance).filter(RiskAcceptance.project_id == project_id)
              .order_by(RiskAcceptance.valid_until.desc()).all()):
        accs_of.setdefault(a.dc_anchor_id, []).append(a)
    up, down, conds = _dependency_graph(db, project_id)

    dcs = ({k for k in current if not k.startswith("n:")} | {k for k in declared if not k.startswith("n:")}
           | set(st["bp_dc"]) | set(accs_of))
    known = dcs | {c[1] for c in conds}
    nba = natives_by_anchor(db, project_id)          # every anchor with natives has a row (V75-7)
    dcs |= set(nba)
    known |= set(nba)
    members, natives = _members(nba)
    dom_rows = db.query(DOMNode.id, DOMNode.label_en, DOMNode.level, DOMNode.parent_id).filter(
        DOMNode.id.in_(known)).all() if known else []
    labels = {i: n for i, n, _lv, _p in dom_rows}
    parent_of = {i: p for i, _n, lv, p in dom_rows if lv == "l3_sub_capability"}
    cur_of, from_of, att_of = {}, {}, {}
    for dc in known:
        if dc in nba:
            continue
        cur = current.get(dc, {})
        if not cur and current.get(parent_of.get(dc)):
            # an L3 whose levels are tracked on its L2: read the parent's levels (shown as such)
            from_of[dc] = parent_of[dc]
            cur = current[from_of[dc]]
        cur_of[dc] = cur
        att_of[dc] = attained(dc, cur, project_rows, taxonomy)
    for k, v in natives.items():
        cur_of[k] = current.get(k, {})
        att_of[k] = attained(v["anchors"][0], cur_of[k], project_rows, taxonomy)
        labels[k] = v["native"].name
    held_by = _cap_by_conditions(att_of, conds, members)
    C = {"today": today, "st": st, "cur_of": cur_of, "att_of": att_of, "from_of": from_of, "held_by": held_by,
         "declared": declared, "accs_of": accs_of, "up": up, "down": down, "labels": labels,
         "project_rows": project_rows, "taxonomy": taxonomy}
    out = {}
    for dc in dcs:
        if dc not in nba:
            out[dc] = _entry(dc, [dc], C)
            continue
        row = _entry(dc, [dc], C)
        row.update({"own": "natives", "status": "natives", "attained": None, "current": {}, "gap": {},
                    "natives": members(dc)})
        out[dc] = row
        for k in members(dc):
            if k not in out:
                out[k] = _entry(k, [a for a in natives[k]["anchors"] if a in dcs] or [dc], C)
    _inherit(out, members)
    return {"today": today, "dcs": out, "labels": {**labels, **{d: out[d]["label"] for d in out}},
            "summary": {s: sum(1 for r in out.values() if r["status"] == s)
                        for s in ("ready", "accepted", "uncovered", "no_requirement")}}


def required_by_dc(db: Session, project_id: int, today: Optional[date] = None) -> dict:
    """{dc: {"required", "profiles": {level: mins}, "accepted_until": iso | None}} for the What-If
    engine: the readiness expected of each DC, and until when its own risk is accepted."""
    project_rows, taxonomy = profile_layers(db, project_id)
    res = compute(db, project_id, today)
    out = {}
    for dc, r in res["dcs"].items():
        if not r["required"] or r["native"]:
            continue
        until = max((a.valid_until for a in r["valid"]), default=None)
        out[dc] = {"required": r["required"],
                   "profiles": {lv: profile_for(dc, lv, project_rows, taxonomy)["mins"] for lv in READINESS_LEVELS},
                   "accepted_until": until.isoformat() if until else None}
    return out


# ── writing ──────────────────────────────────────────────────────────────────

def save_profile(db: Session, project_id: int, *, dc_id: str, level: str, mins: dict, why: str,
                 user_id: Optional[int] = None) -> ReadinessProfile:
    """Project refinement of a readiness profile. The caller commits."""
    why = (why or "").strip()
    if not why:
        raise ValueError("Say why the profile is refined")
    if level not in READINESS_LEVELS:
        raise ValueError(f"Unknown readiness level: {level}")
    if not dc_id or db.get(DOMNode, dc_id) is None:
        raise ValueError("Unknown data capability")
    clean = {}
    for d in PPSD:
        v = (mins.get(d) or "").strip() or None
        if v is not None and v not in PROFILE_MIN_LEVELS:
            raise ValueError(f"Unknown level: {v}")
        clean[d] = None if v == "absent" else v
    row = db.query(ReadinessProfile).filter_by(project_id=project_id, dc_anchor_id=dc_id, level=level).first()
    if row is None:
        row = ReadinessProfile(project_id=project_id, dc_anchor_id=dc_id, level=level, created_by=user_id)
        db.add(row)
    row.min_people, row.min_process, row.min_system, row.min_data = (clean[d] for d in PPSD)
    row.why = why
    return row


def delete_profile(db: Session, project_id: int, profile_id) -> None:
    row = db.query(ReadinessProfile).filter_by(id=int(profile_id), project_id=project_id).first()
    if row is None:
        raise ValueError("Unknown profile")
    db.delete(row)


def _parse_day(raw, what: str) -> date:
    if isinstance(raw, date):
        return raw
    try:
        return datetime.strptime(str(raw or "").strip(), "%Y-%m-%d").date()
    except ValueError:
        raise ValueError(f"Give the {what} as YYYY-MM-DD")


def accept_risk(db: Session, project_id: int, *, dc_id: str, statement: str, nature: str,
                accepted_by: int, valid_until, accepted_on=None, owner: Optional[int] = None,
                compensating_measures: Optional[str] = None, evidence_document_id: Optional[int] = None,
                covers_inherited: bool = False, decision_case_id: Optional[int] = None,
                user_id: Optional[int] = None, today: Optional[date] = None) -> RiskAcceptance:
    """Record the acceptance, by a responsible person, of the risk of using a DC below its required
    readiness (or of the risk it inherits). Nothing is blocked; the snapshot of the gap and of the
    exposure at the time is kept. The caller commits."""
    statement = (statement or "").strip()
    if not statement:
        raise ValueError("Describe the risk being accepted")
    if nature not in RISK_NATURES:
        raise ValueError(f"Unknown nature of risk: {nature}")
    today = today or date.today()
    on = _parse_day(accepted_on, "acceptance date") if accepted_on else today
    until = _parse_day(valid_until, "end of validity")
    if until < on:
        raise ValueError("The acceptance must end after it starts")

    def stakeholder(sid, what):
        if sid in (None, ""):
            return None
        s = db.query(Stakeholder).filter_by(id=int(sid), project_id=project_id).first()
        if s is None:
            raise ValueError(f"Unknown {what} for this project")
        return s
    acceptor = stakeholder(accepted_by, "acceptor")
    if acceptor is None:
        raise ValueError("Name who accepts the risk")
    owner_s = stakeholder(owner, "risk owner")
    r = compute(db, project_id, today).get("dcs", {}).get(dc_id)
    if r is None or r["required"] is None:
        raise ValueError("No critical capability expects anything from this data capability: there is no risk to accept")
    if r["own"] == "ready" and not r["inherited"]:
        raise ValueError("This data capability is ready and inherits no risk: there is nothing to accept")
    if covers_inherited and not r["inherited"]:
        covers_inherited = False
    exposure = {"cc": [c.name for c in r["exposure"]["cc"]], "bp": [b.name for b in r["exposure"]["bp"]],
                "bt": [b.name for b in r["exposure"]["bt"]], "downstream": r["downstream"],
                "inherited": r["inherited"]}
    acc = RiskAcceptance(
        project_id=project_id, dc_anchor_id=r.get("anchor") or dc_id, required_level=r["required"], attained_level=r["attained"],
        gap=json.dumps(r["gap"]), exposure=json.dumps(exposure), statement=statement, nature=nature,
        compensating_measures=(compensating_measures or "").strip() or None,
        owner_stakeholder_id=owner_s.id if owner_s else None, accepted_by_stakeholder_id=acceptor.id,
        accepted_by_ou_id=acceptor.org_unit_id, evidence_document_id=int(evidence_document_id) if evidence_document_id else None,
        accepted_on=on, valid_until=until, covers_inherited=bool(covers_inherited),
        decision_case_id=int(decision_case_id) if decision_case_id else None, recorded_by=user_id)
    db.add(acc)
    return acc


def withdraw(db: Session, project_id: int, acceptance_id, reason: str) -> RiskAcceptance:
    reason = (reason or "").strip()
    if not reason:
        raise ValueError("Say why the acceptance is withdrawn")
    acc = db.query(RiskAcceptance).filter_by(id=int(acceptance_id), project_id=project_id).first()
    if acc is None or acc.status != "active":
        raise ValueError("Unknown or already withdrawn acceptance")
    acc.status, acc.withdrawn_at, acc.withdraw_reason = "withdrawn", utcnow(), reason
    return acc


def unrelated_acceptor(db: Session, r: dict, acc: RiskAcceptance) -> bool:
    """Informative: the acceptor's unit carries none of the exposed CCs / BPs / BTs (when they are
    carried by someone with a unit). Never blocks."""
    carriers = [n.carried_by_stakeholder_id for k in ("cc", "bp", "bt") for n in r["exposure"][k]
                if n.carried_by_stakeholder_id]
    if not carriers or acc.accepted_by_ou_id is None:
        return False
    units = {s.org_unit_id for s in db.query(Stakeholder).filter(Stakeholder.id.in_(carriers)) if s.org_unit_id}
    return bool(units) and acc.accepted_by_ou_id not in units


# ── readiness of natives (F-06 remainder) ────────────────────────────────────

def natives_readiness(db: Session, project_id: int, dc: str, r: dict, res: Optional[dict] = None) -> list:
    """The organisation's own capabilities (natives) mapped to this anchor, each with its own readiness row
    (V75-7: per native, no aggregate — the anchor takes no level from them). A native without own levels is
    listed as not assessed. Read-only: it explains the anchor, it changes nothing."""
    from core.models import DCMapping, DCNative
    from packages.dc_dashboard.services.unit_service import native_key
    res = res if res is not None else compute(db, project_id)
    rows = (db.query(DCMapping, DCNative).join(DCNative, DCMapping.native_id == DCNative.id)
            .filter(DCMapping.project_id == project_id, DCMapping.dom_dc_id == dc).all())
    out, seen = [], set()
    for m, n in rows:
        if n.id in seen:
            continue
        seen.add(n.id)
        row = res["dcs"].get(native_key(n.id)) or {}
        cur = row.get("current") or {}
        item = {"native": n, "key": native_key(n.id), "coverage": m.coverage or "partial", "current": cur,
                "assessed": bool(cur), "attained": row.get("attained") if cur else None,
                "gap": row.get("gap", {}) if cur else {}, "status": row.get("status")}
        item["ready"] = item["attained"] is not None and row.get("own") == "ready"
        out.append(item)
    out.sort(key=lambda x: (x["coverage"] != "full", x["native"].name.lower()))
    return out
