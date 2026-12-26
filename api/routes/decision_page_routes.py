"""
Decision page routes — WP3

Jinja2 server-side rendering for the Decision Case UI.

Endpoints:
  GET /projects/{project_id}/decisions           list_decisions_page
  GET /projects/{project_id}/decisions/{case_id} decision_detail_page

Add to api/main.py:
  from api.routes.decision_page_routes import router as decision_pages_router
  app.include_router(decision_pages_router, prefix="/projects")
"""
from core.timeutil import utcnow

import json
import logging
from typing import Optional

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import and_, desc, or_
from sqlalchemy.orm import Session

from core.auth import get_current_user, get_project_role
from core.database import get_db
from core.models import (
    Project,
    AuditLog,
    User,
    DecisionCase,
    CausalTree,
    DecisionBrief,
    DecisionOption,
    DECISION_CASE_STATES,
    ValidationRecord,
)
from core.errors import internal_error_ref
from core.ai_json import safe_json_field

logger = logging.getLogger("strada.decision_pages")

router = APIRouter(tags=["decision-pages"])

_TEMPLATES = None  # resolved lazily on first request


def _get_templates(request: Request):
    """Return the Jinja2 Templates instance from app state."""
    return request.app.state.templates


def _can_write(role: Optional[str]) -> bool:
    return role in {"analyst", "admin_projet", "admin_strada", "admin"}


def _valid_transitions() -> dict:
    return {
        "draft":         ["qualified", "abandoned"],
        "qualified":     ["options_ready", "abandoned"],
        "options_ready": ["qualified", "abandoned"],     # validated: by a signature only
        "validated":     ["executing"],
        "executing":     ["monitoring", "validated"],
        "monitoring":    ["closed", "executing"],
        "closed":        [],
        "abandoned":     [],
    }


def _enrich_case(case: DecisionCase, db: Session) -> dict:
    """Build a flat dict from a DecisionCase suitable for template rendering."""
    d = {
        "id":                case.id,
        "project_id":        case.project_id,
        "signal_id":         case.signal_id,
        "tension_id":        case.tension_id,
        "collection_run_id": case.collection_run_id,
        "trigger_type":      case.trigger_type,
        "severity":          case.severity,
        "impact_scope":      case.impact_scope,
        "title":             case.title,
        "description":       case.description,
        "owner_id":          case.owner_id,
        "status":            case.status,
        "status_changed_at": case.status_changed_at.isoformat() if case.status_changed_at else None,
        "abandoned_reason":  case.abandoned_reason,
        "no_option_detected": case.no_option_detected,
        "created_by":        case.created_by,
        "created_at":        case.created_at.isoformat() if case.created_at else None,
        "updated_at":        case.updated_at.isoformat() if case.updated_at else None,
        "authority_level":   None,
        "brief_status":      None,
        "owner_name":        None,
        "creator_name":      None,
    }

    # Resolve user display names
    if case.owner_id:
        owner = db.query(User).filter(User.id == case.owner_id).first()
        d["owner_name"] = owner.display_name or owner.username if owner else None
    if case.created_by:
        creator = db.query(User).filter(User.id == case.created_by).first()
        d["creator_name"] = creator.display_name or creator.username if creator else None

    # Pull authority level from triage if available
    if case.impact_triage:
        d["authority_level"] = case.impact_triage.authority_level
    if case.brief:
        d["brief_status"] = case.brief.status

    return d


def journey_of(db: Session, case: DecisionCase, user) -> dict:
    from packages.decisions.services.case_journey_service import view
    return view(db, case, user)


def _case_audit(db: Session, case: DecisionCase) -> list:
    """The last 50 entries that speak of this case: its own, and those of its trees, brief and triage."""
    from core.models import CausalEdge, CausalNode
    trees = [t for (t,) in db.query(CausalTree.id).filter(CausalTree.case_id == case.id)]
    ids = {"decision_case": [case.id], "causal_tree": trees,
           "causal_node": [i for (i,) in db.query(CausalNode.id).filter(CausalNode.tree_id.in_(trees))],
           "causal_edge": [i for (i,) in db.query(CausalEdge.id).filter(CausalEdge.tree_id.in_(trees))],
           "decision_brief": [case.brief.id] if case.brief else [],
           "impact_triage": [case.impact_triage.id] if case.impact_triage else []}
    mine = [and_(AuditLog.entity_type == kind, AuditLog.entity_id.in_([str(i) for i in found]))
            for kind, found in ids.items() if found]
    return (db.query(AuditLog).filter(AuditLog.project_id == case.project_id, or_(*mine))
            .order_by(desc(AuditLog.timestamp)).limit(50).all())


def _build_kpis(cases) -> dict:
    kpis = {s: 0 for s in DECISION_CASE_STATES}
    kpis["no_option"] = 0
    for c in cases:
        if c.status in kpis:
            kpis[c.status] += 1
        if c.no_option_detected:
            kpis["no_option"] += 1
    return kpis


# ═══════════════════════════════════════════════════════════════════════════════
# List page
# ═══════════════════════════════════════════════════════════════════════════════

@router.get("/{project_id}/decisions", response_class=HTMLResponse)
def list_decisions_page(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
):
    """Decision Case list — renders decisions/list.html."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)

    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        return HTMLResponse("Project not found", status_code=404)

    role = get_project_role(db, user, project_id)
    if not role:
        return HTMLResponse("Access denied", status_code=403)

    # Fetch all cases for this project (server-side; client-side filter handles rest)
    cases_orm = (
        db.query(DecisionCase)
        .filter(DecisionCase.project_id == project_id)
        .order_by(desc(DecisionCase.updated_at))
        .all()
    )

    from packages.decisions.services import case_journey_service as journey
    cases = []
    for c in cases_orm:
        step = journey.next_step(db, c)
        cases.append({**_enrich_case(c, db), "step": step["code"], "mine": journey.is_my_turn(db, c, step, user),
                      "waiting_for": [p.display_name or p.username for p in journey.people(db, c, step)]})
    kpis  = _build_kpis(cases_orm)

    templates = _get_templates(request)
    return templates.TemplateResponse(
        request, "decisions/list.html",
        {
            "request":    request,
            "project":    project,
            "cases":      cases,
            "kpis":       kpis,
            "is_writer":  _can_write(role),
            "current_user": user,
        },
    )


# ═══════════════════════════════════════════════════════════════════════════════
# Detail page
# ═══════════════════════════════════════════════════════════════════════════════

@router.get("/{project_id}/decisions/quality", response_class=HTMLResponse)
def quality_dashboard_page(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
):
    """
    DOM-DL Quality Metrics dashboard page.

    Aggregates:
      - KPI metrics from /decisions/quality-metrics JSON endpoint
      - Artefact consumption report from traceability_service
      - EUF threshold settings preview from AppSettings
    """
    from core.models import Project
    from core.auth import get_project_role

    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)

    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        return RedirectResponse(url="/", status_code=302)

    role = get_project_role(db, user, project_id)
    can_write = role in {"analyst", "admin_projet", "admin_strada", "admin"}

    templates = _get_templates(request)

    # ── Quality metrics ────────────────────────────────────────────────────
    from core.models import (
        DecisionCase, DecisionOption, DriftEvent, ValidationRecord
    )

    all_cases = (
        db.query(DecisionCase)
        .filter(DecisionCase.project_id == project_id)
        .all()
    )
    total_cases = len(all_cases)
    metrics = {}
    authority_distribution: dict = {}
    generated_at = utcnow().strftime("%Y-%m-%d %H:%M")
    error = None

    if total_cases > 0:
        case_ids = [c.id for c in all_cases]

        closed = sum(1 for c in all_cases if c.status in ("validated", "closed"))
        no_opt = sum(1 for c in all_cases if c.no_option_detected)

        # Validation velocity
        velocities: list[float] = []
        val_records = (
            db.query(ValidationRecord)
            .filter(
                ValidationRecord.case_id.in_(case_ids),
                ValidationRecord.action.in_(["approve", "accept_no_option"]),
            )
            .all()
        )
        val_by_case = {r.case_id: r.snapshot_at for r in val_records if r.snapshot_at}
        for case in all_cases:
            if case.id in val_by_case and case.status_changed_at:
                delta = (val_by_case[case.id] - case.status_changed_at).total_seconds()
                if delta > 0:
                    velocities.append(delta / 86400)
        avg_vel = round(sum(velocities) / len(velocities), 1) if velocities else None

        # Re-evaluation
        re_eval_cases = len({
            e.case_id for e in
            db.query(DriftEvent)
            .filter(
                DriftEvent.case_id.in_(case_ids),
                DriftEvent.re_evaluation_triggered.is_(True),
            )
            .all()
        })

        # Projection accuracy
        all_drift = db.query(DriftEvent).filter(DriftEvent.case_id.in_(case_ids)).all()
        total_drift = len(all_drift)
        resolved_drift = sum(1 for e in all_drift if e.status == "resolved")
        proj_acc = round(resolved_drift / total_drift, 3) if total_drift else None

        # Option gen rate
        cases_with_opts = (
            db.query(DecisionOption.case_id)
            .filter(
                DecisionOption.case_id.in_(case_ids),
                DecisionOption.status.notin_(["no_option"]),
            )
            .distinct()
            .count()
        )

        metrics = {
            "closure_rate": {
                "value": round(closed / total_cases, 3),
                "numerator": closed, "denominator": total_cases, "unit": "ratio",
            },
            "no_option_rate": {
                "value": round(no_opt / total_cases, 3),
                "numerator": no_opt, "denominator": total_cases, "unit": "ratio",
            },
            "validation_velocity": {
                "value": avg_vel, "unit": "days", "sample": len(velocities),
            },
            "re_evaluation_rate": {
                "value": round(re_eval_cases / total_cases, 3),
                "numerator": re_eval_cases, "denominator": total_cases, "unit": "ratio",
            },
            "projection_accuracy": {
                "value": proj_acc,
                "numerator": resolved_drift, "denominator": total_drift, "unit": "ratio",
            },
            "option_generation_rate": {
                "value": round(cases_with_opts / total_cases, 3),
                "numerator": cases_with_opts, "denominator": total_cases, "unit": "ratio",
            },
        }

        # Authority distribution
        authority_distribution = {"level_1": 0, "level_2": 0, "level_3": 0, "unknown": 0}
        for case in all_cases:
            lvl = case.impact_triage.authority_level if case.impact_triage else "unknown"
            authority_distribution[lvl] = authority_distribution.get(lvl, 0) + 1

    # ── Artefact consumption report ────────────────────────────────────────
    artefact_report = None
    try:
        from packages.decisions.services.traceability_service import (
            get_artefact_consumption_report,
        )
        artefact_report = get_artefact_consumption_report(db, project_id)
    except Exception as exc:
        logger.warning("Artefact report failed: %s", exc)

    # ── EUF settings preview ───────────────────────────────────────────────
    euf_settings = None
    try:
        from core.models import get_setting
        _DOM_DL_KEYS = {
            "dom_dl.euf.usability.threshold":     {"label": "Usability sufficiency threshold", "default": "0.45"},
            "dom_dl.euf.usability.eliminatory":   {"label": "Usability eliminatory threshold",   "default": "0.15"},
            "dom_dl.euf.feasibility.eliminatory": {"label": "Feasibility eliminatory threshold", "default": "0.15"},
            "dom_dl.euf.feasibility.threshold":   {"label": "Feasibility sufficiency threshold",  "default": "0.45"},
            "dom_dl.euf.reversibility.sensitivity": {"label": "Reversibility sensitivity", "default": "0.50"},
            "dom_dl.pareto.usability_weight":     {"label": "Pareto U weight",        "default": "0.40"},
            "dom_dl.pareto.feasibility_weight":   {"label": "Pareto F weight",        "default": "0.40"},
            "dom_dl.pareto.reversibility_weight": {"label": "Pareto R weight",        "default": "0.20"},
        }
        euf_settings = [
            {
                "key": k,
                "label": meta["label"],
                "current_value": get_setting(db, k, meta["default"]),
                "default": meta["default"],
            }
            for k, meta in _DOM_DL_KEYS.items()
        ]
    except Exception as exc:
        logger.warning("EUF settings read failed: %s", exc)

    # Load cadenced reviews for ExCom narrative section
    from core.models import CadencedReview
    from packages.decisions.services.cadenced_review_service import serialise_review
    reviews_raw = (
        db.query(CadencedReview)
        .filter(CadencedReview.project_id == project_id)
        .order_by(CadencedReview.created_at.desc())
        .limit(10)
        .all()
    )
    reviews = [serialise_review(r) for r in reviews_raw]
    from packages.documents.services.semantic_service import calibration_sample

    return templates.TemplateResponse(
        request, "decisions/quality.html",
        {
            "request":                request,
            "project":                project,
            "user": user, "current_user": user,
            "calib_sample":           calibration_sample(db, project_id),
            "role":                   role,
            "can_write":              can_write,
            "total_cases":            total_cases,
            "metrics":                metrics,
            "authority_distribution": authority_distribution,
            "artefact_report":        artefact_report,
            "euf_settings":           euf_settings,
            "reviews":                reviews,
            "generated_at":           generated_at,
            "error":                  error,
        },
    )


@router.get("/{project_id}/decisions/admin/euf-settings-ui", response_class=HTMLResponse)
def euf_settings_ui_page(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
):
    """
    Interactive EUF threshold settings page.

    Displays current AppSettings values with inline HTMX form to update them.
    Write-access only.
    """
    from core.models import Project, get_setting
    from core.auth import get_project_role

    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)

    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        return RedirectResponse(url="/", status_code=302)

    role = get_project_role(db, user, project_id)
    if role not in {"analyst", "admin_projet", "admin_strada", "admin"}:
        return RedirectResponse(
            url=f"/projects/{project_id}/decisions/quality", status_code=302
        )

    _DOM_DL_KEYS_META = {
        "dom_dl.euf.usability.threshold":       {"label": "Usability sufficiency threshold",       "default": "0.45", "range": [0.0, 1.0], "description": "Sufficiency: at or above it the option is good enough; below it (but over the eliminatory threshold) it is kept, deprioritised and annotated"},
        "dom_dl.euf.feasibility.threshold":     {"label": "Feasibility sufficiency threshold",     "default": "0.45", "range": [0.0, 1.0], "description": "Sufficiency: at or above it the option is good enough; below it (but over the eliminatory threshold) it stays viable in the satisficing zone"},
        "dom_dl.euf.usability.eliminatory":     {"label": "Usability eliminatory threshold",   "default": "0.15", "range": [0.0, 1.0], "description": "Any usability sub-criterion below it disqualifies the option"},
        "dom_dl.euf.feasibility.eliminatory":   {"label": "Feasibility eliminatory threshold", "default": "0.15", "range": [0.0, 1.0], "description": "Any feasibility sub-criterion below it disqualifies the option"},
        "dom_dl.euf.reversibility.sensitivity": {"label": "Reversibility sensitivity", "default": "0.50", "range": [0.0, 1.0], "description": "Weight applied to reversibility in the EUF pipeline"},
        "dom_dl.pareto.usability_weight":       {"label": "Pareto — Usability weight",    "default": "0.40", "range": [0.0, 1.0], "description": "Weight of usability in Pareto distance computation"},
        "dom_dl.pareto.feasibility_weight":     {"label": "Pareto — Feasibility weight",  "default": "0.40", "range": [0.0, 1.0], "description": "Weight of feasibility in Pareto distance computation"},
        "dom_dl.pareto.reversibility_weight":   {"label": "Pareto — Reversibility weight","default": "0.20", "range": [0.0, 1.0], "description": "Weight of reversibility in Pareto distance computation"},
        "dom_dl.pareto.reversibility_min":      {"label": "Pareto — Reversibility minimum","default": "0.30","range": [0.0, 1.0], "description": "Minimum reversibility score for satisficing check"},
        **{f"dom_dl.euf.sufficiency.{c}": {
            "label": f"Sufficiency — {c.replace('_', ' ')}", "default": "0.00", "range": [0.0, 1.0],
            "description": "Threshold of its own for this criterion; 0 = only the threshold of the dimension counts"}
           for c in ("reusability", "governability", "cost_value_ratio", "feature_unlock_potential",
                     "dependencies_bound", "data_prerequisites_met", "skill_prerequisites_met", "budget_available",
                     "effort_absorbable")},
    }

    settings_rows = [
        {
            "key": k,
            "label": meta["label"],
            "description": meta["description"],
            "default": meta["default"],
            "range": meta["range"],
            "current_value": get_setting(db, k, meta["default"]),
        }
        for k, meta in _DOM_DL_KEYS_META.items()
    ]

    from packages.decisions.services.inter_cycle_learning_service import recalibrate_thresholds
    templates = _get_templates(request)
    return templates.TemplateResponse(
        request, "decisions/euf_settings.html",
        {
            "request":      request,
            "project":      project,
            "user": user, "current_user": user,
            "role":         role,
            "can_write":    True,
            "recalibration": recalibrate_thresholds(db, project_id), "settings":     settings_rows,
            "project_id":   project_id,
        },
    )


# ── WP3 — Causal Tree standalone page ──────────────────────────────────────

@router.get("/{project_id}/decisions/reviews", response_class=HTMLResponse)
def reviews_list_page(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
):
    """List all CadencedReviews for a project."""
    from core.models import CadencedReview
    from packages.decisions.services.cadenced_review_service import serialise_review

    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)

    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        return RedirectResponse(url="/", status_code=302)

    role = get_project_role(db, user, project_id)
    if not role:
        return RedirectResponse(url="/", status_code=302)

    reviews_orm = (
        db.query(CadencedReview)
        .filter(CadencedReview.project_id == project_id)
        .order_by(desc(CadencedReview.created_at))
        .all()
    )
    reviews = [serialise_review(r) for r in reviews_orm]

    templates = _get_templates(request)
    return templates.TemplateResponse(
        request, "decisions/reviews/list.html",
        {
            "request":    request,
            "project":    project,
            "user": user, "current_user": user,
            "role":       role,
            "is_writer":  _can_write(role),
            "reviews":    reviews,
            "project_id": project_id,
        },
    )


# ── WP11 — Cadenced Review detail / Decision Pack page ─────────────────────

@router.get("/{project_id}/decisions/reviews/{review_id}", response_class=HTMLResponse)
def review_detail_page(
    request: Request,
    project_id: int,
    review_id: int,
    db: Session = Depends(get_db),
):
    """Full ExCom Decision Pack for a CadencedReview."""
    from core.models import CadencedReview
    from packages.decisions.services.cadenced_review_service import (
        serialise_review,
        get_decision_pack,
    )

    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)

    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        return RedirectResponse(url="/", status_code=302)

    role = get_project_role(db, user, project_id)
    if not role:
        return RedirectResponse(url="/", status_code=302)

    review_orm = db.query(CadencedReview).filter(
        CadencedReview.id == review_id,
        CadencedReview.project_id == project_id,
    ).first()
    if not review_orm:
        return RedirectResponse(url=f"/projects/{project_id}/decisions/reviews", status_code=302)

    review = serialise_review(review_orm)

    pack = None
    if review["has_snapshot"]:
        try:
            pack = get_decision_pack(db, review_id)
        except Exception as exc:
            logger.warning("Decision pack assembly failed: %s", exc)

    templates = _get_templates(request)
    return templates.TemplateResponse(
        request, "decisions/reviews/detail.html",
        {
            "request":    request,
            "project":    project,
            "user": user, "current_user": user,
            "role":       role,
            "is_writer":  _can_write(role),
            "review":     review,
            "pack":       pack,
            "project_id": project_id,
        },
    )

# ══════════════════════════════════════════════════════════════════════════════

@router.get("/{project_id}/decisions/portfolio", response_class=HTMLResponse)
def portfolio_rebalancing_page(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
):
    """
    Module 5.2 — Portfolio Rebalancing dashboard.

    Ranks all active DCs by composite Risk-Priority Score and recommends
    a rebalancing action for each: invest | maintain | watch | pause | relaunch.
    """
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)

    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        return RedirectResponse(url="/", status_code=302)

    role = get_project_role(db, user, project_id)
    if role is None:
        return RedirectResponse(url="/", status_code=302)

    snapshot = {}
    error = None
    try:
        from packages.decisions.services.portfolio_rebalancing_service import (
            get_portfolio_snapshot,
        )
        snapshot = get_portfolio_snapshot(db, project_id=project_id)
    except Exception as exc:
        logger.error("portfolio_rebalancing_page: project %d: %s", project_id, exc)
        error = internal_error_ref(exc)

    templates = _get_templates(request)
    return templates.TemplateResponse(
        request, "decisions/portfolio.html",
        {
            "request":     request,
            "project":     project,
            "user": user, "current_user": user,
            "role":        role,
            "can_write":   _can_write(role),
            "snapshot":    snapshot,
            "error":       error,
        },
    )


@router.get("/{project_id}/decisions/portfolio/data")
def portfolio_rebalancing_data(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
):
    """
    Module 5.2 — Portfolio snapshot JSON endpoint.
    Consumed by the portfolio page for async refresh.
    """
    from fastapi.responses import JSONResponse as _JSONResponse
    user = get_current_user(request, db)
    if not user:
        return _JSONResponse({"ok": False, "error": "Not authenticated"}, status_code=401)

    role = get_project_role(db, user, project_id)
    if role is None:
        return _JSONResponse({"ok": False, "error": "Not authorised"}, status_code=403)

    try:
        from packages.decisions.services.portfolio_rebalancing_service import (
            get_portfolio_snapshot,
        )
        snapshot = get_portfolio_snapshot(db, project_id=project_id)
        return _JSONResponse({"ok": True, **snapshot})
    except Exception as exc:
        logger.error("portfolio_data: project %d: %s", project_id, exc)
        return _JSONResponse({"ok": False, "error": internal_error_ref(exc)}, status_code=500)

@router.get("/{project_id}/decisions/{case_id}", response_class=HTMLResponse)
def decision_detail_page(
    request: Request,
    project_id: int,
    case_id: int,
    db: Session = Depends(get_db),
):
    """Decision Case detail — renders decisions/detail.html."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)

    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        return HTMLResponse("Project not found", status_code=404)

    role = get_project_role(db, user, project_id)
    if not role:
        return HTMLResponse("Access denied", status_code=403)

    case_orm = (
        db.query(DecisionCase)
        .filter(DecisionCase.id == case_id, DecisionCase.project_id == project_id)
        .first()
    )
    if not case_orm:
        return HTMLResponse("Decision Case not found", status_code=404)

    case = _enrich_case(case_orm, db)

    # Current causal tree
    tree = (
        db.query(CausalTree)
        .filter(CausalTree.case_id == case_id, CausalTree.is_current == True)  # noqa: E712
        .first()
    )

    # Node label map for edge display (node_id → label)
    node_map = {}
    tree_nodes_json = []
    if tree and tree.nodes:
        node_map = {n.id: n.label for n in tree.nodes}
        # JSON-ready node list for the client (built server-side to avoid Jinja control flow inside the script)
        tree_nodes_json = [
            {
                "id":       n.id,
                "label":    n.label,
                "type":     n.node_type,
                "severity": n.severity_estimate or "medium",
                "root":     bool(n.is_root_cause),
                "dc":       n.ref_dc_anchor_id if n.ref_dc_anchor_id else None,
            }
            for n in tree.nodes
        ]

    # Brief and triage (already eager-loaded via relationship, but query explicitly for clarity)
    brief  = case_orm.brief
    triage = case_orm.impact_triage

    # Enrich brief.sections for template (parse JSON once here)
    brief_sections = {}
    if brief and brief.sections:
        try:
            brief_sections = safe_json_field(brief.sections, default={})
        except (json.JSONDecodeError, TypeError):
            brief_sections = {}

    # Audit log for this case (last 50 entries)
    audit_log = _case_audit(db, case_orm)

    # Resolve audit log user names
    user_ids = list({e.user_id for e in audit_log if e.user_id})
    user_map = {}
    if user_ids:
        users = db.query(User).filter(User.id.in_(user_ids)).all()
        user_map = {u.id: (u.display_name or u.username) for u in users}

    audit_entries = [
        {
            "timestamp":   e.timestamp.isoformat() if e.timestamp else None,
            "action":      e.action,
            "description": e.description,
            "user_name":   user_map.get(e.user_id),
        }
        for e in audit_log
    ]

    # Load validation history (WP9)
    val_records = (
        db.query(ValidationRecord)
        .filter(ValidationRecord.case_id == case_id)
        .order_by(ValidationRecord.snapshot_at.asc())
        .all()
    )
    validation_history = [
        {
            "id": r.id, "authority_level": r.authority_level,
            "action": r.action, "status": r.status,
            "validator_name": r.validator_name, "reason": r.reason,
            "external_evidence_ref": r.external_evidence_ref,
            "snapshot_at": r.snapshot_at.isoformat() if r.snapshot_at else None,
        }
        for r in val_records
    ]

    # Load options for the Options tab (WP8)
    options_orm = (
        db.query(DecisionOption)
        .filter(
            DecisionOption.case_id == case_id,
            DecisionOption.status.notin_(["rejected"]),
        )
        .order_by(
            DecisionOption.pareto_rank.asc().nullslast(),
            DecisionOption.id,
        )
        .all()
    )

    from packages.decisions.services.evaluation_service import unassessed

    def _ser_option(o):
        def _j(f):
            if not f: return []
            try: return safe_json_field(f, default=[])
            except Exception as _e:
                logger.debug("decision_page: JSON field parse failed: %s", _e)
                return []
        return {
            "id": o.id, "title": o.title, "variant": o.variant,
            "status": o.status, "pareto_rank": o.pareto_rank,
            "delta_of_perfection": round(o.delta_of_perfection, 3) if o.delta_of_perfection is not None else None,
            "reversibility_score": round(o.reversibility_score, 3) if o.reversibility_score is not None else None,
            "not_assessed": unassessed(o), "description": o.description,
            "auto_generated": o.auto_generated, "analyst_note": o.analyst_note,
            "rejection_reason": o.rejection_reason,
            "hypotheses": _j(o.hypotheses), "dependencies": _j(o.dependencies),
            "critical_resources": _j(o.critical_resources), "conflict_flags": _j(o.conflict_flags),
            "lever_actions": [{"lever": la.lever_name, "action": la.action_label} for la in (o.lever_actions or [])],
            "usability": {
                "total": round(o.usability.total_score, 3) if o.usability and o.usability.total_score is not None else None,
                "reusability": o.usability.reusability if o.usability else None,
                "governability": o.usability.governability if o.usability else None,
                "cost_value_ratio": o.usability.cost_value_ratio if o.usability else None,
                "feature_unlock_potential": o.usability.feature_unlock_potential if o.usability else None,
                "meets_threshold": o.usability.meets_threshold if o.usability else None,
                "value_deficits": _j(o.usability.value_deficits) if o.usability else [],
            } if o.usability else None,
            "feasibility": {
                "total": round(o.feasibility.total_score, 3) if o.feasibility and o.feasibility.total_score is not None else None,
                "dependencies_bound": o.feasibility.dependencies_bound if o.feasibility else None,
                "budget_available": o.feasibility.budget_available if o.feasibility else None,
                "effort_absorbable": o.feasibility.effort_absorbable if o.feasibility else None,
                "ai_deployability": o.feasibility.ai_deployability if o.feasibility else None,
                "ai_deployability_multiplier": o.feasibility.ai_deployability_multiplier if o.feasibility else None,
                "meets_threshold": o.feasibility.meets_threshold if o.feasibility else None,
                "fragility_flags": _j(o.feasibility.fragility_flags) if o.feasibility else [],
            } if o.feasibility else None,
            "eligibility": o.eligibility.result if o.eligibility else None,
        }

    options = [_ser_option(o) for o in options_orm]

    templates = _get_templates(request)
    return templates.TemplateResponse(
        request, "decisions/detail.html",
        {
            "request":          request,
            "project":          project,
            "case":             case,
            "journey":          journey_of(db, case_orm, user),
            "tree":             tree,
            "tree_nodes_json":  tree_nodes_json,
            "node_map":         node_map,
            "brief":            brief,
            "brief_sections":   brief_sections,
            "triage":           triage,
            "audit_log":        audit_entries,
            "valid_transitions": _valid_transitions(),
            "options":          options,
            "validation_history": validation_history,
            "is_writer":        _can_write(role),
            "current_user":     user,
        },
    )


# ══════════════════════════════════════════════════════════════════════════════
# WP12 — Quality KPI Dashboard + EUF Settings UI
# ══════════════════════════════════════════════════════════════════════════════

@router.get("/{project_id}/decisions/{case_id}/causal-tree", response_class=HTMLResponse)
def causal_tree_page(
    request: Request,
    project_id: int,
    case_id: int,
    db: Session = Depends(get_db),
):
    """Full-screen causal tree view for a Decision Case."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)

    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        return RedirectResponse(url="/", status_code=302)

    role = get_project_role(db, user, project_id)
    case = db.query(DecisionCase).filter(
        DecisionCase.id == case_id,
        DecisionCase.project_id == project_id,
    ).first()
    if not case:
        return RedirectResponse(url=f"/projects/{project_id}/decisions", status_code=302)

    tree = db.query(CausalTree).filter(
        CausalTree.case_id == case_id,
        CausalTree.is_current == True,  # noqa: E712
    ).first()

    node_map = {}
    if tree and tree.nodes:
        node_map = {n.id: n.label for n in tree.nodes}

    all_versions = []
    if tree:
        all_versions = (
            db.query(CausalTree)
            .filter(CausalTree.case_id == case_id)
            .order_by(desc(CausalTree.created_at))
            .all()
        )

    templates = _get_templates(request)
    return templates.TemplateResponse(
        request, "decisions/causal_tree.html",
        {
            "request":      request,
            "project":      project,
            "user": user, "current_user": user,
            "role":         role,
            "is_writer":    _can_write(role),
            "case":         case,
            "tree":         tree,
            "node_map":     node_map,
            "all_versions": all_versions,
            "project_id":   project_id,
        },
    )


# ── WP3 — Brief standalone page ────────────────────────────────────────────

@router.get("/{project_id}/decisions/{case_id}/brief", response_class=HTMLResponse)
def brief_page(
    request: Request,
    project_id: int,
    case_id: int,
    db: Session = Depends(get_db),
):
    """Full-screen Decision Brief view — editable in draft, read-only when frozen."""
    from sqlalchemy import desc as _desc

    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)

    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        return RedirectResponse(url="/", status_code=302)

    role = get_project_role(db, user, project_id)
    case = db.query(DecisionCase).filter(
        DecisionCase.id == case_id,
        DecisionCase.project_id == project_id,
    ).first()
    if not case:
        return RedirectResponse(url=f"/projects/{project_id}/decisions", status_code=302)

    brief = db.query(DecisionBrief).filter(
        DecisionBrief.case_id == case_id,
    ).order_by(_desc(DecisionBrief.created_at)).first()

    sections = {}
    if brief and brief.sections:
        try:
            sections = safe_json_field(brief.sections, default={}) if isinstance(brief.sections, str) else brief.sections
        except Exception as _e:
            logger.debug("decision_page: brief.sections JSON parse failed: %s", _e)
            sections = {}

    templates = _get_templates(request)
    return templates.TemplateResponse(
        request, "decisions/brief.html",
        {
            "request":    request,
            "project":    project,
            "user": user, "current_user": user,
            "role":       role,
            "is_writer":  _can_write(role),
            "case":       case,
            "brief":      brief,
            "journey":    journey_of(db, case, user),
            "sections":   sections,
            "project_id": project_id,
        },
    )


# ── WP11 — Cadenced Reviews list page ──────────────────────────────────────



# ══════════════════════════════════════════════════════════════════════════════
# Gap 1/2/3 — Decision Record + AI Policy pages
# ══════════════════════════════════════════════════════════════════════════════

@router.get("/{project_id}/decisions/{case_id}/record", response_class=HTMLResponse)
def decision_record_page(
    request:    Request,
    project_id: int,
    case_id:    int,
    db: Session = Depends(get_db),
):
    """
    Ph5 DOM-DL — Decision Record page.
    Consolidates: causal tree + options + HITL chain + projection + drift + learning.
    Exportable via existing PDF/PPTX services.
    """
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)

    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        return HTMLResponse("Project not found", status_code=404)

    role = get_project_role(db, user, project_id)
    if not role:
        return HTMLResponse("Access denied", status_code=403)

    case_orm = (
        db.query(DecisionCase)
        .filter(DecisionCase.id == case_id, DecisionCase.project_id == project_id)
        .first()
    )
    if not case_orm:
        return HTMLResponse("Decision Case not found", status_code=404)

    # Generate the record (pure read — never fails for found cases)
    from packages.decisions.services.inter_cycle_learning_service import generate_decision_record
    try:
        record = generate_decision_record(db, case_id)
    except Exception as exc:
        logger.warning("Decision record generation failed for case #%d: %s", case_id, exc)
        record = None

    # AI Policy Profile for this project
    from packages.decisions.services.ai_policy_service import (
        get_active_profile, get_profile_history,
    )
    ai_policy   = get_active_profile(db, project_id)
    ai_history  = get_profile_history(db, project_id, limit=5)

    # Recalibration advisory (non-blocking)
    from packages.decisions.services.inter_cycle_learning_service import recalibrate_thresholds
    try:
        recalibration = recalibrate_thresholds(db, project_id)
    except Exception as _e:
        logger.warning("decision_page: recalibrate_thresholds failed project=%s: %s", project_id, _e)
        recalibration = {"ok": False}

    templates = _get_templates(request)
    return templates.TemplateResponse(
        request, "decisions/record.html",
        {
            "request":       request,
            "project":       project,
            "case":          _enrich_case(case_orm, db),
            "record":        record,
            "ai_policy":     ai_policy.to_dict() if ai_policy else None,
            "ai_history":    ai_history,
            "recalibration": recalibration,
            "is_writer":     _can_write(role),
            "current_user":  user,
        },
    )


# ══════════════════════════════════════════════════════════════════════════════
# Module 5.2 — Portfolio Rebalancing
