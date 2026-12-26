"""
packages/whatif/services/state_service.py — today's picture of a project, as plain data.

The snapshot is what a scenario is applied to. It is built from live data and never written back:

nodes          "a:<anchor id>" and "n:<native id>": label, kind, levels {dim: {current, target}},
               own_levels (a native that carries its own), anchors of a native (with coverage),
               natives of an anchor
realizations   "<re id>": name, lifecycle, forecast dates, budget, running cost, currency, actuals
links          DC↔RE links that change a DC: re, node, budget share (percent or None)
effects        what a RE delivers on a node and dimension, by a date (current revision only); an
               effect on a macro process or an L2 covering L3s applies to the project's DCs below it
prerequisites  effective prerequisites: taxonomy defaults refined by the project layer
stake          anchors a Business Target depends on through critical / highly significant links
"""
from __future__ import annotations

from datetime import date
from typing import Optional

from sqlalchemy.orm import Session

from core import temporal

PPSD = ("people", "process", "system", "data")
STAKE_IMPACTS = ("critical", "highly_significant")


def anchor_key(dc_id: str) -> str:
    return f"a:{dc_id}"


def native_key(native_id: int) -> str:
    return f"n:{native_id}"


def build_snapshot(db: Session, project_id: int, today: Optional[date] = None) -> dict:
    from core.models import (DCMapping, DCNative, DCRELink, DCStateIndicator, DOMNode,
                             ProjectEdge, ProjectNode, REEffect, REPlan, RERunningCostActual)
    from core.taxonomy_prerequisites import default_prerequisites
    today = today or date.today()

    # ── anchors in play ──
    anchors: set = set()
    indicators = (db.query(DCStateIndicator)
                  .filter(DCStateIndicator.project_id == project_id, DCStateIndicator.dimension == "ppsd",
                          DCStateIndicator.dc_anchor_id.isnot(None)).all())
    anchors |= {i.dc_anchor_id for i in indicators}
    links = db.query(DCRELink).filter(DCRELink.project_id == project_id, DCRELink.dc_node_id.isnot(None)).all()
    anchors |= {lk.dc_node_id for lk in links}
    effects_rows = (db.query(REEffect)
                    .filter(REEffect.project_id == project_id, REEffect.superseded_at.is_(None)).all())
    mappings = (db.query(DCMapping)
                .filter(DCMapping.project_id == project_id, DCMapping.native_id.isnot(None),
                        DCMapping.status != "rejected", DCMapping.coverage != "none").all())
    anchors |= {m.dom_dc_id for m in mappings}
    bp_dc = (db.query(ProjectEdge)
             .filter(ProjectEdge.project_id == project_id, ProjectEdge.matrix_type == "ICT",
                     ProjectEdge.target_type == "dom_node").all())
    anchors |= {e.target_id for e in bp_dc}

    dom = {n.id: n for n in db.query(DOMNode).all()}
    children: dict = {}
    for n in dom.values():
        if n.parent_id:
            children.setdefault(n.parent_id, []).append(n.id)

    def below(node_id: str) -> set:
        out, stack = set(), list(children.get(node_id, []))
        while stack:
            c = stack.pop()
            if c not in out:
                out.add(c)
                stack.extend(children.get(c, []))
        return out

    # effects on a node that is not itself in play reach the project's DCs below it
    effect_targets = {}
    for e in effects_rows:
        if e.dom_node_id in anchors:
            effect_targets[e.id] = [e.dom_node_id]
        else:
            under = sorted(below(e.dom_node_id) & anchors)
            effect_targets[e.id] = under or [e.dom_node_id]
            if not under:
                anchors.add(e.dom_node_id)

    nodes: dict = {}
    for dc in sorted(a for a in anchors if a):
        dn = dom.get(dc)
        nodes[anchor_key(dc)] = {"key": anchor_key(dc), "kind": "anchor", "id": dc,
                                 "label": dn.label_en if dn else dc,
                                 "levels": {d: {"current": None, "target": None} for d in PPSD},
                                 "own_levels": True, "natives": [], "anchors": []}
    for i in indicators:
        if i.ppsd_sub in PPSD and anchor_key(i.dc_anchor_id) in nodes:
            lv = nodes[anchor_key(i.dc_anchor_id)]["levels"][i.ppsd_sub]
            lv["current"], lv["target"] = i.current_level, i.commitment_level

    # ── natives ──
    natives = db.query(DCNative).filter(DCNative.project_id == project_id).all()
    nat_levels: dict = {}
    if natives:
        from packages.dc_dashboard.services.state_service import get_native_levels
        nat_levels = get_native_levels(db, [n.id for n in natives])
    for n in natives:
        own = nat_levels.get(n.id, {})
        nodes[native_key(n.id)] = {
            "key": native_key(n.id), "kind": "native", "id": n.id, "label": n.name,
            "levels": {d: {"current": own[d].current_level if d in own else None,
                           "target": own[d].target_level if d in own else None} for d in PPSD},
            "own_levels": any((own[d].current_level or own[d].target_level) for d in own),
            "natives": [], "anchors": []}
    for m in mappings:
        nk, ak = native_key(m.native_id), anchor_key(m.dom_dc_id)
        if nk in nodes and ak in nodes:
            nodes[nk]["anchors"].append({"key": ak, "coverage": m.coverage or "partial"})
            nodes[ak]["natives"].append({"key": nk, "coverage": m.coverage or "partial"})

    # ── realizations ──
    re_ids = {lk.re_node_id for lk in links} | {e.re_node_id for e in effects_rows}
    res: dict = {}
    if re_ids:
        names = dict(db.query(ProjectNode.id, ProjectNode.name).filter(ProjectNode.id.in_(re_ids)).all())
        plans = {p.re_node_id: p for p in db.query(REPlan).filter(REPlan.project_id == project_id,
                                                                    REPlan.re_node_id.in_(re_ids)).all()}
        actuals: dict = {}
        for a in db.query(RERunningCostActual).filter(RERunningCostActual.project_id == project_id,
                                                      RERunningCostActual.re_node_id.in_(re_ids)).all():
            actuals[a.re_node_id] = actuals.get(a.re_node_id, 0.0) + float(a.amount)
        for rid in sorted(re_ids):
            p = plans.get(rid)
            res[str(rid)] = {
                "id": str(rid), "name": names.get(rid, f"#{rid}"), "hypothetical": False,
                "lifecycle": p.lifecycle if p else "proposed",
                "start": p.forecast_start.isoformat() if p and p.forecast_start else None,
                "end": p.forecast_end.isoformat() if p and p.forecast_end else None,
                "build_budget": float(p.build_budget) if p and p.build_budget is not None else None,
                "running_cost": float(p.running_cost) if p and p.running_cost is not None else None,
                "running_cost_years": p.running_cost_years if p else None,
                "currency": (p.currency if p else None) or "—",
                "actuals": actuals.get(rid, 0.0),
            }

    snap_links = [{"re": str(lk.re_node_id), "node": anchor_key(lk.dc_node_id), "dc_action": lk.dc_action,
                   "share": float(lk.budget_share) if lk.budget_share is not None else None}
                  for lk in links if lk.dc_action]

    effects = []
    for e in effects_rows:
        for dc in effect_targets[e.id]:
            effects.append({"id": f"e{e.id}" + ("" if len(effect_targets[e.id]) == 1 else f":{dc}"),
                            "re": str(e.re_node_id), "node": anchor_key(dc), "dimension": e.dimension,
                            "to_level": e.to_level,
                            "date": e.effect_date.isoformat() if e.effect_date else
                                    (res.get(str(e.re_node_id), {}).get("end")),
                            "via": None if dc == e.dom_node_id else e.dom_node_id})

    # ── prerequisites: taxonomy defaults, then the project layer ──
    from core.models import DCPrerequisite
    eff: dict = {}
    for p in default_prerequisites():
        eff[(p["source"], p["target"], p["dimension"])] = dict(p)
    for p in db.query(DCPrerequisite).filter(DCPrerequisite.project_id == project_id).all():
        k = (p.source, p.target, p.dimension)
        if p.action == "waive":
            if k in eff:
                eff[k]["waived"] = {"why": p.why, "id": p.id}
            continue
        base = eff.get(k)
        eff[k] = {"source": p.source, "target": p.target, "dimension": p.dimension, "min_level": p.min_level,
                  "why": p.why, "layer": "project", "id": p.id,
                  "overrides": ({"min_level": base["min_level"], "why": base["why"]}
                                if base and base.get("layer") == "taxonomy" else None)}
    prerequisites = [p for p in eff.values() if not p.get("waived")]
    waived = [p for p in eff.values() if p.get("waived")]

    # ── stake: anchors a Business Target depends on through strong links ──
    edges = db.query(ProjectEdge).filter(ProjectEdge.project_id == project_id,
                                         ProjectEdge.matrix_type.in_(("ICT", "IMP"))).all()
    strong = [e for e in edges if e.impact in STAKE_IMPACTS]
    bp_of_dc: dict = {}
    for e in strong:
        if e.matrix_type == "ICT" and e.target_type == "dom_node":
            bp_of_dc.setdefault(e.target_id, set()).add(e.source_id)
    cc_of_bp, bt_of_cc = {}, {}
    for e in strong:
        if e.matrix_type == "ICT" and e.target_type != "dom_node":
            cc_of_bp.setdefault(e.target_id, set()).add(e.source_id)
        if e.matrix_type == "IMP":
            bt_of_cc.setdefault(e.target_id, set()).add(e.source_id)
    bt_ids: dict = {}
    for dc, bps in bp_of_dc.items():
        bts = {bt for bp in bps for cc in cc_of_bp.get(bp, ()) for bt in bt_of_cc.get(cc, ())}
        if bts:
            bt_ids[dc] = bts
    bt_names = {}
    all_bt = {int(b) for s in bt_ids.values() for b in s if str(b).isdigit()}
    if all_bt:
        bt_names = {str(i): n for i, n in db.query(ProjectNode.id, ProjectNode.name).filter(ProjectNode.id.in_(all_bt))}
    stake = {anchor_key(dc): sorted(bt_names.get(str(b), f"#{b}") for b in bts) for dc, bts in bt_ids.items()}
    # F-07: anchors at stake through a dummy CC / BP are a coarse attachment ("cc" skips two levels)
    from packages.matrices.services.structure_service import coarse_map
    coarse_dc = coarse_map(db, project_id)["dc"]
    coarse = {anchor_key(dc): coarse_dc[dc] for dc in bt_ids if dc in coarse_dc}
    # F-06: the readiness each anchor must reach (expected by the CCs) and its accepted risk
    from packages.readiness.services.readiness_service import profile_for, profile_layers, required_by_dc
    from packages.readiness.services.relations_service import conditions, effective
    readiness = {anchor_key(dc): v for dc, v in required_by_dc(db, project_id, today).items()
                 if anchor_key(dc) in nodes}
    p_rows, p_tax = profile_layers(db, project_id)
    readiness_profiles = {k: {lv: profile_for(n["id"], lv, p_rows, p_tax)["mins"] for lv in ("basic", "on_par", "leading")}
                          for k, n in nodes.items() if n.get("kind") == "anchor"}
    readiness_conditions = [(anchor_key(d), anchor_key(src), k, j) for d, src, k, j in conditions(effective(db, project_id))
                            if anchor_key(d) in nodes and anchor_key(src) in nodes]

    return {"project_id": project_id, "today": today.isoformat(), "nodes": nodes, "realizations": res,
            "links": snap_links, "effects": effects, "prerequisites": prerequisites, "waived": waived,
            "stake": stake, "coarse": coarse, "readiness": readiness,
            "readiness_profiles": readiness_profiles, "readiness_conditions": readiness_conditions}


def checkpoints_from(values) -> list:
    """Normalised checkpoint labels, sorted by their last day; invalid values dropped."""
    out = []
    for v in values or []:
        n = temporal.normalize(v)
        if n and n not in out:
            out.append(n)
    return sorted(out, key=lambda c: temporal.period_bounds(c)[1])
