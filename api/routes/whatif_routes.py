"""
api/routes/whatif_routes.py — What-If simulation mode (F-04). HTML pages and form posts.

Fixed segments (compare, natives, prerequisites) are declared before /{scenario_id}.
"""
from __future__ import annotations

import logging
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from core.auth import get_current_user, get_project_role, get_sidebar_context_for_user, log_action
from core.database import get_db
from core.models import Project

logger = logging.getLogger("strada.whatif")
router = APIRouter(prefix="/projects/{project_id}/whatif", tags=["whatif"])

PPSD = ("people", "process", "system", "data")
LEVELS = ("absent", "basic", "on_par", "leading")


def _ctx(request: Request, db: Session, project_id: int):
    user = get_current_user(request, db)
    if not user:
        return None, None, RedirectResponse("/login", status_code=303)
    if db.get(Project, project_id) is None:
        return None, None, HTMLResponse("Not found", status_code=404)
    ctx = get_sidebar_context_for_user(db, project_id, user.id, user=user)
    role = get_project_role(db, user, project_id)
    ctx.update({"request": request, "current_user": user, "data_context": "dc",
                "can_write": role in ("admin", "analyst") or getattr(user, "role", "") == "admin",
                "can_align": role in ("admin", "analyst", "semantic_engineer") or getattr(user, "role", "") == "admin",
                "error": request.query_params.get("error"), "PPSD": PPSD, "LEVELS": LEVELS})
    return user, ctx, None


def _deny(project_id: int, path: str = ""):
    return RedirectResponse(f"/projects/{project_id}/whatif{path}?error={quote('Read-only access.')}",
                            status_code=303)


def _back(project_id: int, path: str, error: Optional[str] = None):
    return RedirectResponse(f"/projects/{project_id}/whatif{path}" + (f"?error={quote(error)}" if error else ""),
                            status_code=303)


def _labels(snap: dict) -> dict:
    out = {k: n["label"] for k, n in snap["nodes"].items()}
    out.update({k: r["name"] for k, r in snap["realizations"].items()})
    return out


def _checkpoint_list(raw: str) -> list:
    return [c.strip() for c in (raw or "").replace(";", ",").split(",") if c.strip()]


# ── scenarios: list and create ───────────────────────────────────────────────

@router.get("", response_class=HTMLResponse)
def whatif_home(request: Request, project_id: int, db: Session = Depends(get_db)):
    user, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    from packages.whatif.services import scenario_service as svc
    from packages.whatif.services.state_service import build_snapshot
    snap = build_snapshot(db, project_id)
    ctx.update({"scenarios": svc.list_scenarios(db, project_id, include_archived=True),
                "checkpoints_of": svc.checkpoints_of, "mutations_of": svc.mutations_of,
                "n_nodes": len(snap["nodes"]), "n_prereqs": len(snap["prerequisites"]),
                "n_natives": sum(1 for n in snap["nodes"].values() if n["kind"] == "native"),
                "n_unanchored": sum(1 for n in snap["nodes"].values() if n["kind"] == "native" and not n["anchors"])})
    return request.app.state.templates.TemplateResponse(request, "whatif/index.html", ctx)


@router.post("")
async def whatif_create(request: Request, project_id: int, db: Session = Depends(get_db)):
    user, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    if not ctx["can_write"]:
        return _deny(project_id)
    form = await request.form()
    from packages.whatif.services import scenario_service as svc
    try:
        sc = svc.create(db, project_id, name=form.get("name"), purpose=form.get("purpose"),
                        checkpoints=_checkpoint_list(form.get("checkpoints")), user_id=user.id)
    except ValueError as e:
        db.rollback()
        return _back(project_id, "", str(e))
    log_action(db, user, "created", f"What-If scenario '{sc.name}'", entity_type="whatif_scenario",
               entity_id=str(sc.id), project_id=project_id)
    db.commit()
    return _back(project_id, f"/{sc.id}")


# ── compare ──────────────────────────────────────────────────────────────────

@router.get("/compare", response_class=HTMLResponse)
def whatif_compare(request: Request, project_id: int, db: Session = Depends(get_db)):
    user, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    from packages.whatif.services import scenario_service as svc
    ids = [int(i) for i in request.query_params.getlist("ids") if str(i).isdigit()][:4]
    scenarios = [s for s in (svc.get(db, project_id, i) for i in ids) if s is not None]
    if len(scenarios) < 2:
        return _back(project_id, "", "Choose two to four scenarios to compare.")
    cmp = svc.compare(db, scenarios)
    db.commit()                                   # last_computed_at
    ctx.update({"scenarios": scenarios, "cmp": cmp})
    return request.app.state.templates.TemplateResponse(request, "whatif/compare.html", ctx)


# ── natives ──────────────────────────────────────────────────────────────────

@router.get("/natives", response_class=HTMLResponse)
def whatif_natives(request: Request, project_id: int, db: Session = Depends(get_db)):
    user, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    from core.models import DCMapping, DCNative, DOMNode, OrgUnit
    from core.models import ProjectNode
    from packages.dc_dashboard.services.native_service import coverage_share, covered_components, native_links
    from packages.dc_dashboard.services.state_service import get_native_levels
    natives = db.query(DCNative).filter(DCNative.project_id == project_id).order_by(DCNative.name).all()
    levels: dict = {}
    maps: dict = {}
    links: dict = {}
    if natives:
        ids = [n.id for n in natives]
        levels = get_native_levels(db, ids)
        links = native_links(db, project_id, ids)
        for m in db.query(DCMapping).filter(DCMapping.native_id.in_(ids)).all():
            maps.setdefault(m.native_id, []).append(m)
    anchors = (db.query(DOMNode).filter(DOMNode.level.in_(("l2_capability", "l3_sub_capability")))
               .order_by(DOMNode.id).all())
    realizations = (db.query(ProjectNode).filter(ProjectNode.project_id == project_id, ProjectNode.level == "realization")
                    .order_by(ProjectNode.name).all())
    ctx.update({"links": links, "realizations": realizations, "re_names": {r.id: r.name for r in realizations},
                "share_of": coverage_share, "components_of": covered_components})
    from core.models import ProjectMember, User
    ctx["holders"] = (db.query(User).join(ProjectMember, ProjectMember.user_id == User.id)
                      .filter(ProjectMember.project_id == project_id).order_by(User.display_name).all())
    ctx.update({"natives": natives, "levels": levels, "maps": maps, "anchors": anchors,
                "anchor_labels": {a.id: a.label_en for a in anchors},
                "org_units": db.query(OrgUnit).filter(OrgUnit.project_id == project_id).order_by(OrgUnit.name).all()})
    return request.app.state.templates.TemplateResponse(request, "whatif/natives.html", ctx)


@router.post("/natives")
async def whatif_native_save(request: Request, project_id: int, db: Session = Depends(get_db)):
    user, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    if not ctx["can_align"]:
        return _deny(project_id, "/natives")
    form = await request.form()
    from packages.whatif.services import scenario_service as svc
    try:
        raw_id = str(form.get("native_id") or "")
        n = svc.save_native(db, project_id, native_id=int(raw_id) if raw_id.isdigit() else None,
                            name=form.get("name"), description=form.get("description"),
                            owner_ou_id=int(form.get("owner_ou_id")) if str(form.get("owner_ou_id") or "").isdigit() else None,
                            user_id=user.id)
        svc.set_native_levels(db, n, {d: {"current": form.get(f"{d}_current"), "target": form.get(f"{d}_target"),
                                          "current_note": form.get(f"{d}_current_note"),
                                          "target_note": form.get(f"{d}_target_note")} for d in PPSD
                                      if f"{d}_current" in form or f"{d}_target" in form}, user.id)
        anchor = (form.get("anchor") or "").strip()
        if anchor:
            svc.map_native(db, project_id, n, dc_id=anchor, coverage=form.get("coverage") or "partial",
                           components=form.getlist("covers") if "covers" in form else None,
                           perimeter=form.get("perimeter"))
    except ValueError as e:
        db.rollback()
        return _back(project_id, "/natives", str(e))
    log_action(db, user, "updated", f"Native capability '{n.name}'", entity_type="dc_native",
               entity_id=str(n.id), project_id=project_id)
    db.commit()
    return RedirectResponse(f"/projects/{project_id}/whatif/natives#native-{n.id}", status_code=303)


@router.post("/natives/{native_id}/holder")
async def whatif_native_holder(request: Request, project_id: int, native_id: int, db: Session = Depends(get_db)):
    """The native's own holder (PA-R7; project admin): empty = it follows the holder of its anchors."""
    from core.auth import get_project_role
    from core.models import DCNative, ProjectMember
    user, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    if get_project_role(db, user, project_id) != "admin":
        return _deny(project_id, "/natives")
    raw = str((await request.form()).get("user_id") or "")
    uid = int(raw) if raw.isdigit() else None
    n = db.query(DCNative).filter(DCNative.id == native_id, DCNative.project_id == project_id).first()
    if n is None or (uid and db.query(ProjectMember.user_id).filter(ProjectMember.project_id == project_id,
                                                               ProjectMember.user_id == uid).first() is None):
        return _back(project_id, "/natives", "The holder must be a member of the project.")
    n.assigned_to = uid
    log_action(db, user, "updated", f"Holder of native capability '{n.name}'", entity_type="dc_native",
               entity_id=str(n.id), project_id=project_id)
    db.commit()
    return RedirectResponse(f"/projects/{project_id}/whatif/natives#native-{n.id}", status_code=303)


@router.post("/natives/{native_id}/realizations")
async def whatif_native_link(request: Request, project_id: int, native_id: int, db: Session = Depends(get_db)):
    """Link a realization to a native DC: it relies on it (with the level it needs) and / or changes it."""
    user, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    if not ctx["can_write"]:
        return _deny(project_id, "/natives")
    form = await request.form()
    from packages.dc_dashboard.services import native_service as ns
    raw = str(form.get("re_node_id") or "")
    try:
        ns.upsert_native_link(db, project_id=project_id, native_id=native_id,
                              re_node_id=int(raw) if raw.isdigit() else 0,
                              reliance=form.get("reliance"), criticality=form.get("criticality"),
                              dc_action=form.get("dc_action"), required_level=form.get("required_level"),
                              notes=form.get("notes"), user_id=user.id)
    except ValueError as e:
        db.rollback()
        return _back(project_id, "/natives", str(e))
    log_action(db, user, "updated", f"Realization #{raw} linked to native capability #{native_id}",
               entity_type="dc_native", entity_id=str(native_id), project_id=project_id)
    db.commit()
    return RedirectResponse(f"/projects/{project_id}/whatif/natives#native-{native_id}", status_code=303)


@router.post("/natives/{native_id}/realizations/remove")
async def whatif_native_unlink(request: Request, project_id: int, native_id: int, db: Session = Depends(get_db)):
    user, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    if not ctx["can_write"]:
        return _deny(project_id, "/natives")
    form = await request.form()
    from packages.dc_dashboard.services import native_service as ns
    raw = str(form.get("re_node_id") or "")
    if raw.isdigit() and ns.delete_native_link(db, project_id=project_id, native_id=native_id, re_node_id=int(raw)):
        log_action(db, user, "deleted", f"Realization #{raw} unlinked from native capability #{native_id}",
                   entity_type="dc_native", entity_id=str(native_id), project_id=project_id)
        db.commit()
    return RedirectResponse(f"/projects/{project_id}/whatif/natives#native-{native_id}", status_code=303)


@router.post("/natives/{native_id}/unmap")
async def whatif_native_unmap(request: Request, project_id: int, native_id: int, db: Session = Depends(get_db)):
    user, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    if not ctx["can_align"]:
        return _deny(project_id, "/natives")
    from core.models import DCNative
    from packages.whatif.services import scenario_service as svc
    n = db.query(DCNative).filter(DCNative.id == native_id, DCNative.project_id == project_id).first()
    form = await request.form()
    if n is not None:
        svc.unmap_native(db, project_id, n, str(form.get("anchor") or ""))
        db.commit()
    return RedirectResponse(f"/projects/{project_id}/whatif/natives#native-{native_id}", status_code=303)


@router.post("/natives/{native_id}/delete")
async def whatif_native_delete(request: Request, project_id: int, native_id: int, db: Session = Depends(get_db)):
    user, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    if not ctx["can_align"]:
        return _deny(project_id, "/natives")
    from core.models import DCNative
    from packages.whatif.services import scenario_service as svc
    n = db.query(DCNative).filter(DCNative.id == native_id, DCNative.project_id == project_id).first()
    if n is not None:
        name = n.name
        svc.delete_native(db, project_id, n)
        log_action(db, user, "deleted", f"Native capability '{name}'", entity_type="dc_native",
                   entity_id=str(native_id), project_id=project_id)
        db.commit()
    return _back(project_id, "/natives")


# ── prerequisites ────────────────────────────────────────────────────────────

@router.get("/prerequisites", response_class=HTMLResponse)
def whatif_prerequisites(request: Request, project_id: int, db: Session = Depends(get_db)):
    user, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    from core.models import DCPrerequisite
    from core.taxonomy_prerequisites import default_prerequisites
    from packages.whatif.services.state_service import build_snapshot
    snap = build_snapshot(db, project_id)
    ctx.update({"snap": snap, "labels": _labels(snap), "defaults": list(default_prerequisites()),
                "project_rows": db.query(DCPrerequisite).filter(DCPrerequisite.project_id == project_id)
                .order_by(DCPrerequisite.id).all(),
                "node_options": sorted(((k, n["label"], n["kind"]) for k, n in snap["nodes"].items()),
                                       key=lambda x: (x[2], x[1].lower()))})
    return request.app.state.templates.TemplateResponse(request, "whatif/prerequisites.html", ctx)


@router.post("/prerequisites")
async def whatif_prerequisite_save(request: Request, project_id: int, db: Session = Depends(get_db)):
    user, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    if not ctx["can_write"]:
        return _deny(project_id, "/prerequisites")
    form = await request.form()
    from packages.whatif.services import scenario_service as svc
    from packages.whatif.services.state_service import build_snapshot
    try:
        row = svc.save_prerequisite(db, project_id, source=form.get("source") or "", target=form.get("target") or "",
                                    dimension=form.get("dimension") or "all", min_level=form.get("min_level") or None,
                                    action=form.get("action") or "add", why=form.get("why") or "",
                                    user_id=user.id, nodes=build_snapshot(db, project_id)["nodes"])
    except ValueError as e:
        db.rollback()
        return _back(project_id, "/prerequisites", str(e))
    log_action(db, user, "updated", f"Prerequisite {row.source} → {row.target} ({row.dimension}, {row.action})",
               entity_type="dc_prerequisite", entity_id=str(row.id), project_id=project_id)
    db.commit()
    return _back(project_id, "/prerequisites")


@router.post("/prerequisites/{prereq_id}/delete")
async def whatif_prerequisite_delete(request: Request, project_id: int, prereq_id: int, db: Session = Depends(get_db)):
    user, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    if not ctx["can_write"]:
        return _deny(project_id, "/prerequisites")
    from core.models import DCPrerequisite
    row = db.query(DCPrerequisite).filter(DCPrerequisite.id == prereq_id, DCPrerequisite.project_id == project_id).first()
    if row is not None:
        db.delete(row)
        db.commit()
    return _back(project_id, "/prerequisites")


# ── one scenario ─────────────────────────────────────────────────────────────

@router.get("/{scenario_id}", response_class=HTMLResponse)
def whatif_scenario(request: Request, project_id: int, scenario_id: int, db: Session = Depends(get_db)):
    user, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    from core.models import DecisionCase
    from packages.whatif.services import scenario_service as svc
    from packages.whatif.services import simulation_service as sim
    from packages.whatif.services.state_service import build_snapshot
    sc = svc.get(db, project_id, scenario_id)
    if sc is None:
        return _back(project_id, "", "Scenario not found.")
    snap = build_snapshot(db, project_id)
    result = svc.compute(db, sc, snap)
    baseline = sim.run(snap, [], svc.checkpoints_of(sc))
    db.commit()                                   # last_computed_at
    labels = _labels(snap)
    muts = svc.mutations_of(sc)
    ctx.update({
        "sc": sc, "result": result, "baseline": baseline, "labels": labels,
        "checkpoints": svc.checkpoints_of(sc), "mutations": muts,
        "described": [svc.describe(m, labels) for m in muts],
        "nodes": sorted(((k, n["label"], n["kind"]) for k, n in snap["nodes"].items()), key=lambda x: (x[2], x[1].lower())),
        "realizations": sorted(((k, r["name"]) for k, r in snap["realizations"].items()), key=lambda x: x[1].lower()),
        "effects": [(e["id"], f"{labels.get(e['re'], e['re'])} → {labels.get(e['node'], e['node'])} / "
                              f"{e['dimension']} → {e['to_level']} ({e['date'] or '?'})") for e in snap["effects"]],
        "open_cases": db.query(DecisionCase).filter(DecisionCase.project_id == project_id,
                                                    DecisionCase.status.notin_(("closed", "abandoned")))
        .order_by(DecisionCase.id.desc()).all(),
        "mutation_types": sim.MUTATION_TYPES,
        "timeline": _trajectories(result, snap["today"]),
    })
    return request.app.state.templates.TemplateResponse(request, "whatif/scenario.html", ctx)


def _trajectories(result: dict, today: str) -> dict:
    """Geometry (percent) of the level changes of each target, from today to the last checkpoint."""
    from datetime import date as _d
    cps = result["checkpoints"]
    if not cps:
        return {"rows": {}, "marks": []}
    start, end = _d.fromisoformat(today), _d.fromisoformat(cps[-1]["end"])
    span = max(1, (end - start).days)

    def x(iso):
        return round(min(100.0, max(0.0, (_d.fromisoformat(iso) - start).days / span * 100)), 2)
    rows: dict = {}
    for ev in result["events"]:
        rows.setdefault((ev["node"], ev["dimension"]), []).append(
            {"x": x(ev["date"]), "level": ev["level"], "date": ev["date"], "beyond": ev["date"] > cps[-1]["end"],
             "assumption": ev["assumption"]})
    return {"rows": {f"{k[0]}|{k[1]}": v for k, v in rows.items()},
            "marks": [{"x": x(c["end"]), "label": c["label"]} for c in cps]}


@router.post("/{scenario_id}/meta")
async def whatif_meta(request: Request, project_id: int, scenario_id: int, db: Session = Depends(get_db)):
    user, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    if not ctx["can_write"]:
        return _deny(project_id, f"/{scenario_id}")
    from packages.whatif.services import scenario_service as svc
    sc = svc.get(db, project_id, scenario_id)
    if sc is None:
        return _back(project_id, "", "Scenario not found.")
    form = await request.form()
    try:
        svc.update_meta(sc, name=form.get("name"), purpose=form.get("purpose"),
                        checkpoints=_checkpoint_list(form.get("checkpoints")) if "checkpoints" in form else None,
                        status=form.get("status") or None)
    except ValueError as e:
        db.rollback()
        return _back(project_id, f"/{scenario_id}", str(e))
    db.commit()
    return _back(project_id, f"/{scenario_id}")


def _mutation_from_form(form) -> dict:
    t = form.get("type")
    g = lambda k: (str(form.get(k) or "").strip() or None)  # noqa: E731

    def num(k):
        v = g(k)
        try:
            return float(v) if v is not None else None
        except ValueError:
            raise ValueError(f"'{k.replace('_', ' ')}' must be a number.")
    m: dict = {"type": t, "why": g("why") or ""}
    if t == "set_level":
        m.update(node=g("node"), dimension=g("dimension"), level=g("level"), date=g("date"))
    elif t == "set_target":
        m.update(node=g("node"), dimension=g("dimension"), level=g("level"))
    elif t == "shift_re":
        m.update(re=g("re"), months=int(num("months") or 0))
    elif t == "set_re":
        m.update(re=g("re"), lifecycle=g("lifecycle"), build_budget=num("build_budget"),
                 running_cost=num("running_cost"), start=g("start"), end=g("end"))
    elif t == "cancel_re":
        m.update(re=g("re"))
    elif t == "add_re":
        m.update(re=None, name=g("name"), start=g("start"), end=g("end"), build_budget=num("build_budget"),
                 running_cost=num("running_cost"),
                 running_cost_years=int(num("running_cost_years")) if num("running_cost_years") else None,
                 currency=g("currency") or "EUR", lifecycle=g("lifecycle") or "proposed",
                 effects=([{"node": g("node"), "dimension": g("dimension"), "to_level": g("level"), "date": g("date")}]
                          if g("node") and g("dimension") and g("level") else []),
                 links=([{"node": g("node"), "share": num("share")}] if g("node") else []))
        if not m["name"]:
            raise ValueError("Give the new realization a name.")
    elif t == "add_effect":
        m.update(re=g("re"), node=g("node"), dimension=g("dimension"), to_level=g("level"), date=g("date"))
    elif t == "set_effect":
        m.update(effect=g("effect"), to_level=g("level"), date=g("date"))
    elif t == "remove_effect":
        m.update(effect=g("effect"))
    elif t == "set_share":
        m.update(re=g("re"), node=g("node"), share=num("share"))
    elif t in ("add_prereq", "remove_prereq"):
        m.update(source=g("source"), target=g("node"), dimension=g("dimension") or "all")
        if t == "add_prereq":
            m["min_level"] = g("level")
    elif t == "accept_risk":
        m.update(node=g("node"), until=g("date"))
    return {k: v for k, v in m.items() if v is not None or k in ("share", "date")}


@router.post("/{scenario_id}/mutations")
async def whatif_add_mutation(request: Request, project_id: int, scenario_id: int, db: Session = Depends(get_db)):
    user, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    if not ctx["can_write"]:
        return _deny(project_id, f"/{scenario_id}")
    from packages.whatif.services import scenario_service as svc
    sc = svc.get(db, project_id, scenario_id)
    if sc is None:
        return _back(project_id, "", "Scenario not found.")
    try:
        svc.add_mutation(sc, _mutation_from_form(await request.form()))
    except ValueError as e:
        db.rollback()
        return _back(project_id, f"/{scenario_id}", str(e))
    db.commit()
    return RedirectResponse(f"/projects/{project_id}/whatif/{scenario_id}#changes", status_code=303)


@router.post("/{scenario_id}/mutations/{index}/delete")
async def whatif_remove_mutation(request: Request, project_id: int, scenario_id: int, index: int,
                                 db: Session = Depends(get_db)):
    user, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    if not ctx["can_write"]:
        return _deny(project_id, f"/{scenario_id}")
    from packages.whatif.services import scenario_service as svc
    sc = svc.get(db, project_id, scenario_id)
    if sc is None:
        return _back(project_id, "", "Scenario not found.")
    try:
        svc.remove_mutation(sc, index)
    except ValueError as e:
        return _back(project_id, f"/{scenario_id}", str(e))
    db.commit()
    return RedirectResponse(f"/projects/{project_id}/whatif/{scenario_id}#changes", status_code=303)


@router.post("/{scenario_id}/duplicate")
async def whatif_duplicate(request: Request, project_id: int, scenario_id: int, db: Session = Depends(get_db)):
    user, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    if not ctx["can_write"]:
        return _deny(project_id, f"/{scenario_id}")
    from packages.whatif.services import scenario_service as svc
    sc = svc.get(db, project_id, scenario_id)
    if sc is None:
        return _back(project_id, "", "Scenario not found.")
    copy_ = svc.duplicate(db, sc, user.id)
    db.commit()
    return _back(project_id, f"/{copy_.id}")


@router.post("/{scenario_id}/promote")
async def whatif_promote(request: Request, project_id: int, scenario_id: int, db: Session = Depends(get_db)):
    user, ctx, resp = _ctx(request, db, project_id)
    if resp:
        return resp
    if not ctx["can_write"]:
        return _deny(project_id, f"/{scenario_id}")
    from packages.whatif.services import scenario_service as svc
    from packages.whatif.services.state_service import build_snapshot
    sc = svc.get(db, project_id, scenario_id)
    if sc is None:
        return _back(project_id, "", "Scenario not found.")
    form = await request.form()
    raw = str(form.get("case_id") or "")
    try:
        opt = svc.promote(db, sc, case_id=int(raw) if raw.isdigit() else -1, user_id=user.id,
                          labels=_labels(build_snapshot(db, project_id)))
    except ValueError as e:
        db.rollback()
        return _back(project_id, f"/{scenario_id}", str(e))
    log_action(db, user, "created", f"What-If scenario '{sc.name}' promoted to option #{opt.id} of case #{opt.case_id}",
               entity_type="decision_option", entity_id=str(opt.id), project_id=project_id)
    db.commit()
    return RedirectResponse(f"/projects/{project_id}/decisions/{opt.case_id}", status_code=303)
