from fastapi import HTTPException
import json
from core.ai_json import safe_json_field
import logging

from fastapi import Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from core.database import get_db
from core.dc_tree import get_dc_anchor_tree
from core.models import (
    Project, User,
)
from core.auth import (
    get_current_user, get_project_role,
)

from api.routes.projects_pkg._shared import router, logger

# ── DC Dashboard (v0.20) ───────────────────────────────────────────────────────


def _anchor_picture(db, project_id: int, dc_anchor_id: str) -> dict:
    """The natives of the anchor with their levels (V75-2): an anchor with natives has no level of its own."""
    from packages.dc_dashboard.services.native_service import anchor_picture
    return anchor_picture(db, project_id, dc_anchor_id)


def _dc_ruptures(db, project_id: int, dc_anchor_id: str) -> list:
    """Ruptures, exposures, recoveries and enablements of the anchor and of its natives (V75-3)."""
    from core.models import DCMapping
    from packages.documents.services.rupture_service import check_overdue_recoveries, ruptures_for
    if check_overdue_recoveries(db, project_id):
        db.commit()
    natives = [m.native_id for m in db.query(DCMapping).filter(DCMapping.project_id == project_id,
                                                               DCMapping.dom_dc_id == dc_anchor_id,
                                                               DCMapping.native_id.isnot(None)).all()]
    return ruptures_for(db, project_id, dc_anchor_id=dc_anchor_id, native_ids=natives)


def _dc_budget_table(db, project_id: int, dc_anchor_id: str) -> dict:
    """F-01: allocated / committed / consumed contributed by the REs that change the DC."""
    from packages.matrices.services.re_plan_service import dc_budget_table
    return dc_budget_table(db, project_id=project_id, dc_node_id=dc_anchor_id)

def _native_health(db, project_id: int, dc_ids: list) -> dict:
    """Health of each native, by anchor (V75-7b); an empty dict when it cannot be computed."""
    try:
        from packages.excom.services.executive_summary_service import native_health_by_anchor
        return native_health_by_anchor(db, project_id=project_id, dc_anchor_ids=dc_ids)
    except Exception as exc:  # noqa: BLE001
        logger.warning("native_health_by_anchor failed: %s", exc)
        return {}


@router.get("/{project_id}/dc-dashboard", response_class=HTMLResponse)
def dc_dashboard(request: Request, project_id: int, db: Session = Depends(get_db)):
    """DC State Dashboard — overview of all active DCs with PPSD/Budget/Roadmap/DOCycle state."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse("/login", status_code=302)

    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise HTTPException(404, "Project not found")
    user_project_role = get_project_role(db, user, project_id)
    if user_project_role is None:
        raise HTTPException(403, "Access to this project is not authorised.")

    from packages.dc_dashboard.services.state_service import (
        get_project_dc_overview, get_ppsd_trends_batch,
    )

    overview = get_project_dc_overview(db, project_id=project_id)

    # v0.40 — PPSD trend arrows per DC
    dc_ids = [row["dc_anchor_id"] for row in overview]
    try:
        ppsd_trends = get_ppsd_trends_batch(db, project_id=project_id, dc_anchor_ids=dc_ids)
    except Exception as _e:
        logger.warning("get_ppsd_trends_batch failed: %s", _e)
        ppsd_trends = {}

    # v0.45 — FR-04: DC Health Scores
    from packages.excom.services.executive_summary_service import compute_dc_health_scores_batch
    try:
        health_scores = compute_dc_health_scores_batch(db, project_id=project_id, dc_anchor_ids=dc_ids)
    except Exception as _hs_err:
        logger.warning("compute_dc_health_scores_batch failed: %s", _hs_err)
        health_scores = {}
    native_health = _native_health(db, project_id, dc_ids)

    # Build summary inline — no FastAPI dependency injection needed here
    by_state: dict = {}
    for row in overview:
        s = row["do_cycle_state"]
        by_state[s] = by_state.get(s, 0) + 1
    total = len(overview)
    transmitted = by_state.get("plan_transmitted", 0)
    summary = {
        "total_dc": total,
        "plan_transmitted": transmitted,
        "completion_pct": round(transmitted / total * 100) if total else 0,
        "by_state": by_state,
    }

    from core.auth import get_sidebar_context_for_user

    # Build dc_tree and use its order to sort overview hierarchically
    dc_tree = get_dc_anchor_tree(db, project_id=project_id)

    # Build sort-key map: dc_anchor_id → (macro_idx, l1_idx, l2_idx)
    _sort_keys: dict = {}
    for m_idx, macro in enumerate(dc_tree):
        for l1_idx, l1 in enumerate(macro["l1s"]):
            _sort_keys[l1["id"]] = (m_idx, l1_idx, 0)
            for l2_idx, l2 in enumerate(l1["l2s"]):
                _sort_keys[l2["id"]] = (m_idx, l1_idx, l2_idx + 1)

    # Re-sort overview by DOM hierarchy order (macro → L1 → L2)
    overview.sort(key=lambda x: _sort_keys.get(x["dc_anchor_id"], (999, 999, 999)))

    ctx = get_sidebar_context_for_user(db, project_id, user.id, user=user)
    ctx.update({
        "request":           request,
        "current_user":      user,
        "data_context":      "dc",
        "all_users":         db.query(User).filter(User.active == True).order_by(User.display_name).all(),
        "overview":          overview,
        "summary":           summary,
        "ppsd_trends":       ppsd_trends,
        "health_scores":     health_scores,
        "native_health":     native_health,
        "user_project_role": ctx.get("user_project_role"),
        "is_writer":         ctx.get("is_writer", False),
        "dc_tree":           dc_tree,
    })
    # Build COMPLETE dc_id → macro/l1 lookup (includes L3 drill-down nodes)
    from core.models import DOMNode as _DOMNodeDash
    _all_nodes_dash = {n.id: n for n in db.query(_DOMNodeDash).all()}

    def _resolve_dash(nid):
        n = _all_nodes_dash.get(nid)
        if not n: return ("", nid)
        if n.level == "l2_capability":
            p = _all_nodes_dash.get(n.parent_id)
            return (p.label_en.replace("Data ","").upper() if p else "", nid)
        if n.level == "l3_sub_capability":
            p = _all_nodes_dash.get(n.parent_id)
            gp = _all_nodes_dash.get(p.parent_id) if p else None
            return (gp.label_en.replace("Data ","").upper() if gp else "", p.id if p else nid)
        return ("", nid)

    ctx["dc_to_macro"] = {nid: _resolve_dash(nid)[0] for nid in _all_nodes_dash if _resolve_dash(nid)[0]}
    ctx["dc_to_l1"]    = {nid: _resolve_dash(nid)[1] for nid in _all_nodes_dash if _resolve_dash(nid)[0]}

    # Active DC ids (from DOMActivation)
    from core.models import DOMActivation as _DOMActDash
    _dash_active_ids: set = {
        act.dom_node_id
        for act in db.query(_DOMActDash).filter(
            _DOMActDash.project_id == project_id,
            _DOMActDash.active == True,
        ).all()
    }
    ctx["dc_active_ids"] = _dash_active_ids

    # Full DOM tree in depth-first order
    _dash_dom_raw = (
        db.query(_DOMNodeDash)
        .filter(_DOMNodeDash.level.in_(["macro_process", "l2_capability", "l3_sub_capability"]))
        .order_by(_DOMNodeDash.sort_order)
        .all()
    )
    _dash_children: dict = {}
    _dash_macros: list = []
    for _n in _dash_dom_raw:
        if _n.level == "macro_process":
            _dash_macros.append(_n)
        else:
            _dash_children.setdefault(_n.parent_id, []).append(_n)
    _dash_full: list = []
    for _m in _dash_macros:
        _dash_full.append(_m)
        for _l1 in _dash_children.get(_m.id, []):
            _dash_full.append(_l1)
            for _l2 in _dash_children.get(_l1.id, []):
                _dash_full.append(_l2)
    ctx["dc_full_tree"] = [
        {"dc_id": _n.id, "dc_name": _n.label_en or _n.id,
         "dc_level": _n.level, "definition": _n.definition_en or ""}
        for _n in _dash_full
    ]
    # overview indexed by dc_anchor_id for O(1) template lookup
    ctx["ov_map_ctx"] = {row["dc_anchor_id"]: row for row in overview}
    return request.app.state.templates.TemplateResponse(request, "dc_dashboard/index.html", ctx)


@router.get("/{project_id}/dc-dashboard/{dc_anchor_id:path}", response_class=HTMLResponse)
def dc_detail(
    request: Request,
    project_id: int,
    dc_anchor_id: str,
    db: Session = Depends(get_db),
):
    """Single DC detail view — state indicators, history, signals, accountability."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse("/login", status_code=302)

    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise HTTPException(404)

    from packages.dc_dashboard.services.state_service import (
        get_dc_state, get_dc_history,
        build_trajectory_chart_data,
    )
    from core.models import DOMNode, Signal
    from core.auth import get_sidebar_context_for_user

    dom_node = db.query(DOMNode).filter(DOMNode.id == dc_anchor_id).first()
    state    = get_dc_state(db, project_id=project_id, dc_anchor_id=dc_anchor_id)
    history  = get_dc_history(db, project_id=project_id,
                               dc_anchor_id=dc_anchor_id, limit=30)

    # v0.40 — PPSD trajectory chart data
    try:
        trajectory_data = build_trajectory_chart_data(
            db, project_id=project_id, dc_anchor_id=dc_anchor_id
        )
    except Exception as _e:
        logger.warning("build_trajectory_chart_data failed for %s: %s", dc_anchor_id, _e)
        trajectory_data = {"by_date": {"labels": [], "datasets": []},
                           "by_run":  {"labels": [], "datasets": []},
                           "collection_runs": [], "status_scale": {}}

    signals = (
        db.query(Signal)
        .filter(
            Signal.project_id   == project_id,
            Signal.dc_anchor_id == dc_anchor_id,
            Signal.status.in_(["validated", "reformulated"]),
            Signal.temporal_status != "superseded",
        )
        .order_by(Signal.created_at.desc())
        .limit(20)
        .all()
    )

    from packages.documents.services.tension_service import get_tensions_for_project

    tensions_dc = get_tensions_for_project(
        db, project_id=project_id,
        dc_anchor_id=dc_anchor_id,
        status="active", limit=20,
    )

    from packages.tif.services.tif_service import get_tif_summary, get_projections

    tif_summary  = get_tif_summary(db, project_id=project_id, dc_anchor_id=dc_anchor_id)
    tif_projs_raw = get_projections(db, project_id=project_id, dc_anchor_id=dc_anchor_id, limit=10)

    # get_projections returns dicts; normalize for template
    def _enrich_proj(p: dict) -> dict:
        import json as _j
        ps = {}
        try: ps = _j.loads(p.get("projected_state") or "{}") if isinstance(p.get("projected_state"), str) else (p.get("projected_state") or {})
        except Exception as _e:
            logging.getLogger("strada.projects").debug("dashboard: projected_state JSON parse failed: %s", _e)
        return {
            "id":               p.get("id"),
            "horizon_periods":  p.get("horizon_periods", 2),
            "horizon_date":     (p.get("horizon_date") or "")[:10],
            "projected_state":  ps,
            "realized":         p.get("realized_state") is not None,
            "accuracy_score":   round(p["accuracy_score"], 2) if p.get("accuracy_score") is not None else None,
            "projected_at":     (p.get("projected_at") or "")[:10],
            "projection_basis": p.get("projection_basis") or "",
        }

    tif_projs = [_enrich_proj(p) for p in tif_projs_raw]

    _upr = get_project_role(db, user, project_id)
    ctx = get_sidebar_context_for_user(db, project_id, user.id)
    ctx.update({
        "request":           request,
        "current_user":      user,
        "data_context":      "dc",
        "dc_anchor_id":      dc_anchor_id,
        "dom_node":          dom_node,
        "state":             state,
        "history":           history,
        "signals":           signals,
        "tensions_dc":       tensions_dc,
        "budget_table":      _dc_budget_table(db, project_id, dc_anchor_id),
        "anchor_picture":    _anchor_picture(db, project_id, dc_anchor_id),
        "dc_ruptures":       _dc_ruptures(db, project_id, dc_anchor_id),
        "tif_summary":       tif_summary,
        "tif_projs":         tif_projs,
        "tif_projs_json":    json.dumps(tif_projs),
        "trajectory_data_json": json.dumps(trajectory_data),
        "user_project_role": ctx.get("user_project_role"),
        "is_writer":         ctx.get("is_writer", False),
        "all_users":         db.query(User).filter(User.active == True).order_by(User.display_name).all(),
    })
    return request.app.state.templates.TemplateResponse(
        request, "dc_dashboard/detail.html", ctx)


@router.get("/{project_id}/tif/timeline", response_class=HTMLResponse)
def tif_timeline(request: Request, project_id: int, db: Session = Depends(get_db)):
    """TIF timeline of one DC: signals over the period they speak of, when they were written,
    DC history when it is true, collections, decisions and today."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse("/login", status_code=302)
    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise HTTPException(404)
    from core.auth import get_sidebar_context_for_user
    from packages.tif.services.timeline_service import build_dc_timeline, dcs_with_signals
    dcs = dcs_with_signals(db, project_id)
    wanted = request.query_params.get("dc")
    dc = wanted if wanted and any(d[0] == wanted for d in dcs) else (dcs[0][0] if dcs else None)
    ctx = get_sidebar_context_for_user(db, project_id, user.id, user=user)
    from packages.tif.services.timeline_service import projected_events
    from packages.whatif.services import scenario_service as wsv
    scenarios = wsv.list_scenarios(db, project_id)
    raw = request.query_params.get("scenario", "")
    projection = None
    if dc and raw.isdigit():
        try:
            projection = projected_events(db, project_id, dc, int(raw))
        except Exception as e:  # noqa: BLE001 — a scenario that no longer computes must not break the page
            from core.errors import internal_error_ref
            ctx_err = internal_error_ref(e)
            projection = {"id": int(raw), "name": ctx_err, "events": []}
    ctx.update({
        "request": request, "current_user": user, "data_context": "dc",
        "dcs": dcs, "dc": dc, "scenarios": scenarios, "scenario_id": int(raw) if raw.isdigit() else None,
        "timeline": build_dc_timeline(db, project_id, dc, projection=projection) if dc else None,
    })
    return request.app.state.templates.TemplateResponse(request, "tif/timeline.html", ctx)


@router.get("/{project_id}/tif", response_class=HTMLResponse)
def tif_dashboard(request: Request, project_id: int, db: Session = Depends(get_db)):
    """Temporal Intelligence Framework — project-level overview of all DC projections."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse("/login", status_code=302)

    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise HTTPException(404)

    from core.auth import get_sidebar_context_for_user
    from core.models import DOMNode, FutureProjection, DCPerformanceWindow
    from packages.tif.services.tif_service import (
        get_project_tif_overview, compute_dm_performance_profile, get_tif_metrics_full,
    )
    from packages.collection_runs.services.collection_run_service import (
        list_runs as _list_runs, get_baseline_run as _get_baseline_run,
    )
    from sqlalchemy import func

    # TIF overview metrics
    tif_overview = get_project_tif_overview(db, project_id=project_id)

    # DM Performance Profile (radar)
    try:
        dm_profile = compute_dm_performance_profile(db, project_id=project_id)
    except Exception as _e:
        logger.debug("tif_dashboard: dm_profile unavailable for project %d: %s", project_id, _e)
        dm_profile = {"computed": False}

    # N-1 DM profile for radar overlay — use previous closed CollectionRun
    dm_profile_n1 = {"computed": False}
    try:
        from core.models import CollectionRun
        runs = db.query(CollectionRun).filter(
            CollectionRun.project_id == project_id,
            CollectionRun.status     == "closed",
        ).order_by(CollectionRun.closed_at.desc()).limit(2).all()
        if len(runs) >= 2:
            dm_profile_n1 = compute_dm_performance_profile(
                db, project_id=project_id,
                until=runs[1].closed_at,
            )
    except Exception as _n1_e:
        logger.debug("tif_dashboard: N-1 profile failed: %s", _n1_e)

    # All open projections (unrealized)
    open_projections = (
        db.query(FutureProjection)
        .filter(
            FutureProjection.project_id == project_id,
            FutureProjection.realized_state.is_(None),
        )
        .order_by(FutureProjection.projected_at.desc())
        .all()
    )

    # All realized projections (last 20)
    realized_projections = (
        db.query(FutureProjection)
        .filter(
            FutureProjection.project_id == project_id,
            FutureProjection.realized_state.isnot(None),
        )
        .order_by(FutureProjection.realized_at.desc())
        .limit(20)
        .all()
    )

    # Latest DCPerformanceWindow per DC anchor
    subq = (
        db.query(
            DCPerformanceWindow.dc_anchor_id,
            func.max(DCPerformanceWindow.computed_at).label("latest"),
        )
        .filter(DCPerformanceWindow.project_id == project_id)
        .group_by(DCPerformanceWindow.dc_anchor_id)
        .subquery()
    )
    dc_windows = (
        db.query(DCPerformanceWindow)
        .join(subq,
              (DCPerformanceWindow.dc_anchor_id == subq.c.dc_anchor_id) &
              (DCPerformanceWindow.computed_at   == subq.c.latest))
        .filter(DCPerformanceWindow.project_id == project_id)
        .all()
    )

    # Enrich with DOM node labels
    dc_ids    = list({w.dc_anchor_id for w in dc_windows} |
                     {p.dc_anchor_id for p in open_projections + realized_projections})
    dom_nodes = {n.id: n for n in db.query(DOMNode).filter(DOMNode.id.in_(dc_ids)).all()}

    # Collection runs for period selector
    collection_runs = _list_runs(db, project_id=project_id)
    baseline_run    = _get_baseline_run(db, project_id=project_id)

    def _proj_dict(p):
        ps = safe_json_field(p.projected_state, default={}, expect_type=dict)
        rs = safe_json_field(p.realized_state,  default={}, expect_type=dict)
        dn = dom_nodes.get(p.dc_anchor_id)
        return {
            "id":               p.id,
            "dc_anchor_id":     p.dc_anchor_id,
            "dc_label":         (dn.label_en if dn else p.dc_anchor_id),
            "projected_at":     p.projected_at.strftime("%Y-%m-%d") if p.projected_at else "",
            "horizon_periods":  p.horizon_periods,
            "horizon_date":     p.horizon_date.strftime("%Y-%m-%d") if p.horizon_date else "",
            "projected_state":  ps,
            "realized_state":   rs,
            "realized_at":      p.realized_at.strftime("%Y-%m-%d") if p.realized_at else None,
            "accuracy_score":   round(p.accuracy_score, 2) if p.accuracy_score is not None else None,
            "projection_basis": p.projection_basis or "",
            "baseline_run_id":  p.baseline_run_id,
        }

    def _win_dict(w):
        dn = dom_nodes.get(w.dc_anchor_id)
        return {
            "dc_anchor_id":              w.dc_anchor_id,
            "dc_label":                  (dn.label_en if dn else w.dc_anchor_id),
            "computed_at":               w.computed_at.strftime("%Y-%m-%d") if w.computed_at else "",
            "window_n":                  w.window_n,
            "predictive_accuracy":       w.predictive_accuracy,
            "stability_index":           w.stability_index,
            "silent_drift":              w.silent_drift,
            "factual_revision_rate":     w.factual_revision_rate,
            "interpretive_revision_rate": w.interpretive_revision_rate,
            "response_velocity_days":    w.response_velocity_days,
            "decision_count":            w.decision_count,
            "effective_decisions":       w.effective_decisions,
        }

    ctx = get_sidebar_context_for_user(db, project_id, user.id)
    ctx.update({
        "request":               request,
        "current_user":          user,
        "data_context":          "dc",
        "tif_overview":          tif_overview,
        "dm_profile":            dm_profile,
        "dm_profile_json":       json.dumps(dm_profile),
        "dm_profile_n1_json":    json.dumps(dm_profile_n1),
        "open_projections":      [_proj_dict(p) for p in open_projections],
        "realized_projections":  [_proj_dict(p) for p in realized_projections],
        "dc_windows":            [_win_dict(w) for w in dc_windows],
        "dc_windows_json":       json.dumps([_win_dict(w) for w in dc_windows]),
        "tif_metrics_full":      get_tif_metrics_full(db, project_id=project_id),
        "dom_nodes":             dom_nodes,
        "collection_runs":       collection_runs,
        "baseline_run":          baseline_run,
    })
    _dc_tree_tif = get_dc_anchor_tree(db, project_id=project_id)
    from core.models import DOMNode as _DOMNodeTIF, DOMActivation as _DOMActTIF
    _all_nodes_tif = {n.id: n for n in db.query(_DOMNodeTIF).all()}

    def _resolve_tif(nid):
        n = _all_nodes_tif.get(nid)
        if not n: return ("", nid, "")
        if n.level == "l2_capability":
            p = _all_nodes_tif.get(n.parent_id)
            return (p.label_en.replace("Data ","").upper() if p else "", nid, p.id if p else "")
        if n.level == "l3_sub_capability":
            p = _all_nodes_tif.get(n.parent_id)
            gp = _all_nodes_tif.get(p.parent_id) if p else None
            return (gp.label_en.replace("Data ","").upper() if gp else "", p.id if p else nid, gp.id if gp else "")
        if n.level == "macro_process":
            return (n.label_en.replace("Data ","").upper(), nid, nid)
        return ("", nid, "")

    ctx["dc_tree"]          = _dc_tree_tif
    ctx["tif_dc_to_macro"]  = {nid: _resolve_tif(nid)[0] for nid in _all_nodes_tif if _resolve_tif(nid)[0]}
    ctx["tif_dc_to_l1"]     = {nid: _resolve_tif(nid)[1] for nid in _all_nodes_tif if _resolve_tif(nid)[0]}
    ctx["tif_dc_to_macro_id"] = {nid: _resolve_tif(nid)[2] for nid in _all_nodes_tif if _resolve_tif(nid)[0]}

    # dc_windows indexed by dc_anchor_id for O(1) template lookup
    ctx["dc_windows_by_id"] = {w["dc_anchor_id"]: w for w in ctx["dc_windows"]}

    # Active DC ids
    _tif_active_ids = {
        act.dom_node_id
        for act in db.query(_DOMActTIF).filter(
            _DOMActTIF.project_id == project_id,
            _DOMActTIF.active == True,
        ).all()
    }
    ctx["tif_active_ids"] = _tif_active_ids

    # Full DOM tree in depth-first order for Metrics DC table
    _tif_dom_raw = (
        db.query(_DOMNodeTIF)
        .filter(_DOMNodeTIF.level.in_(["macro_process", "l2_capability", "l3_sub_capability"]))
        .order_by(_DOMNodeTIF.sort_order)
        .all()
    )
    _tif_children: dict = {}
    _tif_macros: list = []
    for _n in _tif_dom_raw:
        if _n.level == "macro_process":
            _tif_macros.append(_n)
        else:
            _tif_children.setdefault(_n.parent_id, []).append(_n)
    _tif_full: list = []
    for _m in _tif_macros:
        _tif_full.append(_m)
        for _l1 in _tif_children.get(_m.id, []):
            _tif_full.append(_l1)
            for _l2 in _tif_children.get(_l1.id, []):
                _tif_full.append(_l2)
    ctx["tif_dc_full_tree"] = [
        {"dc_id": _n.id, "dc_name": _n.label_en or _n.id, "dc_level": _n.level, "parent_id": _n.parent_id}
        for _n in _tif_full
    ]
    # ORG-05: native labels for DC Native toggle
    try:
        from core.dc_tree import _build_native_label_map
        ctx["tif_native_labels"] = _build_native_label_map(db, project_id)
    except Exception as _e:
        logging.getLogger("strada.projects").warning("dashboard: tif_native_labels failed project=%s: %s", project_id, _e)
        ctx["tif_native_labels"] = {}
    # Temporal follow-up: expired promises (scanned here and by the daily sweep), undated signals
    from packages.documents.services import temporal_service as _ts
    try:
        _scan = _ts.scan_expired_promises(db, project_id)
        if _scan["tensions"] or _scan["proposed_no_effect"]:
            db.commit()
    except Exception as _e:  # noqa: BLE001 — the dashboard renders without the follow-up
        db.rollback()
        logging.getLogger("strada.projects").warning("tif: expired-promise scan failed project=%s: %s", project_id, _e)
    ctx["undated_signals"]      = _ts.undated_signals(db, project_id)
    ctx["promises_no_effect"]   = _ts.proposed_no_effect(db, project_id)
    from core.models import SignalTension as _ST
    ctx["expired_promise_tensions"] = (db.query(func.count(_ST.id))
                                       .filter(_ST.project_id == project_id, _ST.kind == "expired_promise",
                                               _ST.status == "active").scalar() or 0)
    return request.app.state.templates.TemplateResponse(request, "tif/dashboard.html", ctx)


@router.get("/{project_id}/evolution", response_class=HTMLResponse)
def evolution_dashboard(request: Request, project_id: int, db: Session = Depends(get_db)):
    """Inter-period comparison — Baseline vs N+1 evolution of the DOM."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse("/login", status_code=302)

    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        raise HTTPException(404)

    from core.auth import get_sidebar_context_for_user
    from core.models import Signal
    from packages.collection_runs.services.collection_run_service import (
        list_runs as _list_runs,
        get_baseline_run as _get_baseline_run,
        compute_node_deltas,
        get_score_delta,
    )

    collection_runs = _list_runs(db, project_id=project_id)
    baseline_run    = _get_baseline_run(db, project_id=project_id)

    # Determine which two runs to compare (from query params or default baseline vs latest)
    run_a_id = request.query_params.get("from")
    run_b_id = request.query_params.get("to")

    run_a = run_b = None
    if run_a_id and run_a_id.isdigit():
        run_a = next((r for r in collection_runs if r.id == int(run_a_id)), None)
    if run_b_id and run_b_id.isdigit():
        run_b = next((r for r in collection_runs if r.id == int(run_b_id)), None)

    # Defaults: compare baseline → most recent non-baseline
    if not run_a and baseline_run:
        run_a = baseline_run
    if not run_b:
        non_baseline = [r for r in collection_runs
                        if not r.is_baseline and r.status in ("active", "closed")]
        run_b = non_baseline[0] if non_baseline else None

    # Compute deltas if both runs exist
    node_deltas    = {}
    score_deltas   = []
    signal_summary = {}
    LEVELS = ("business_target", "critical_capability", "business_process", "realization")

    if run_a and run_b and run_a.id != run_b.id:
        # Node deltas per level
        for level in LEVELS:
            node_deltas[level] = compute_node_deltas(
                db, project_id=project_id,
                run_a_id=run_a.id, run_b_id=run_b.id,
                level=level,
            )

        # Score deltas (from MatrixScoreSnapshot)
        try:
            score_deltas = get_score_delta(
                db, project_id=project_id,
                run_a_id=run_a.id, run_b_id=run_b.id,
            )
        except Exception as _e:
            logger.debug("evolution_dashboard: score_delta unavailable for project %d: %s", project_id, _e)
            score_deltas = []

        # Signal comparison per period
        for label, run_id in [(run_a.period_label, run_a.id),
                               (run_b.period_label, run_b.id)]:
            sigs = db.query(Signal).filter(
                Signal.project_id        == project_id,
                Signal.collection_run_id == run_id,
            ).all()
            signal_summary[label] = {
                "total":         len(sigs),
                "validated":     sum(1 for s in sigs if s.status == "validated"),
                "by_direction": {
                    "reinforcement":  sum(1 for s in sigs if s.direction == "reinforcement"),
                    "degradation":    sum(1 for s in sigs if s.direction == "degradation"),
                    "uncertain":      sum(1 for s in sigs if s.direction == "uncertain"),
                },
                "by_dimension": {
                    d: sum(1 for s in sigs if s.ppsd_dimension == d)
                    for d in ("people", "process", "system", "data")
                },
            }


    # Score delta summary by matrix
    score_delta_by_matrix: dict = {}
    for d in score_deltas:
        mt = d["matrix_type"]
        score_delta_by_matrix.setdefault(mt, {"new": 0, "changed": 0, "removed": 0})
        status = d.get("delta_status", "")
        if status in score_delta_by_matrix[mt]:
            score_delta_by_matrix[mt][status] += 1

    # Pre-compute summary totals for template
    total_new     = sum(node_deltas.get(l, {}).get("counts", {}).get("new", 0)      for l in LEVELS)
    total_removed = sum(node_deltas.get(l, {}).get("counts", {}).get("removed", 0)  for l in LEVELS)

    ctx = get_sidebar_context_for_user(db, project_id, user.id)
    ctx.update({
        "request":               request,
        "current_user":          user,
        "data_context":          "dc",
        "collection_runs":       collection_runs,
        "baseline_run":          baseline_run,
        "run_a":                 run_a,
        "run_b":                 run_b,
        "node_deltas":           node_deltas,
        "node_deltas_json":      json.dumps(node_deltas),
        "score_deltas":          score_deltas,
        "score_deltas_json":     json.dumps(score_deltas),
        "score_delta_by_matrix": score_delta_by_matrix,
        "signal_summary":        signal_summary,
        "signal_summary_json":   json.dumps(signal_summary),
        "LEVELS":                LEVELS,
        "total_new":             total_new,
        "total_removed":         total_removed,
    })
    return request.app.state.templates.TemplateResponse(request, "tif/evolution.html", ctx)


