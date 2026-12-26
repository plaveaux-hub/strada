from core.timeutil import utcnow
import json
from core.ai_json import safe_json_field
import logging

from fastapi import Depends, Request, Form
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from sqlalchemy.orm import Session

from core.database import get_db
from core.i18n import get_lang_from_request as _get_lang, get_translator as _get_t
from core.models import (
    Project, ProjectNode, DOMActivation, DOMNode, ProjectEdge,
    get_setting, set_setting,
)
from typing import Optional

from core.auth import (
    can_create_project,
    get_current_user, log_action,
    get_project_role, get_unread_notification_count,
)

from api.routes.projects_pkg._shared import api_router, router, logger, _require_user
from core.errors import internal_error_ref

@router.get("/", response_class=HTMLResponse)
def list_projects(request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    from core.models import ProjectMember
    from sqlalchemy import func

    # Membership filter: Admin STRADA sees all, others see only their projects
    if getattr(user, "role", None) == "admin":
        accessible_ids = None
    else:
        member_rows = db.query(ProjectMember.project_id).filter(
            ProjectMember.user_id == user.id
        ).all()
        accessible_ids = {r[0] for r in member_rows}

    def _filter(q):
        if accessible_ids is not None:
            q = q.filter(Project.id.in_(accessible_ids))
        return q

    projects = _filter(
        db.query(Project).filter(Project.archived == False)
    ).order_by(Project.updated_at.desc()).all()
    archived = _filter(
        db.query(Project).filter(Project.archived == True)
    ).order_by(Project.updated_at.desc()).all()

    all_ids = [p.id for p in list(projects) + list(archived)]

    node_counts = {
        pid: cnt for pid, cnt in
        db.query(ProjectNode.project_id, func.count(ProjectNode.id))
          .filter(ProjectNode.project_id.in_(all_ids))
          .group_by(ProjectNode.project_id).all()
    } if all_ids else {}

    edge_counts = {
        pid: cnt for pid, cnt in
        db.query(ProjectEdge.project_id, func.count(ProjectEdge.id))
          .filter(ProjectEdge.project_id.in_(all_ids))
          .group_by(ProjectEdge.project_id).all()
    } if all_ids else {}

    dom_counts = {
        pid: cnt for pid, cnt in
        db.query(DOMActivation.project_id, func.count(DOMActivation.id))
          .filter(DOMActivation.project_id.in_(all_ids), DOMActivation.active == True)
          .group_by(DOMActivation.project_id).all()
    } if all_ids else {}

    proj_stats = {
        pid: {
            "nodes": node_counts.get(pid, 0),
            "edges": edge_counts.get(pid, 0),
            "dom":   dom_counts.get(pid, 0),
        }
        for pid in all_ids
    }

    # User role per project (for UI badges)
    if getattr(user, "role", None) == "admin":
        user_roles = {pid: "admin" for pid in all_ids}
    else:
        user_roles = {
            m.project_id: m.role
            for m in db.query(ProjectMember).filter(
                ProjectMember.user_id == user.id,
                ProjectMember.project_id.in_(all_ids),
            ).all()
        }

    unread_count = get_unread_notification_count(db, user.id)

    # DC assigned to this user per project
    if all_ids:
        dc_rows = db.query(
            DOMActivation.project_id, func.count(DOMActivation.id)
        ).filter(
            DOMActivation.project_id.in_(all_ids),
            DOMActivation.assigned_to == user.id,
            DOMActivation.active == True,
        ).group_by(DOMActivation.project_id).all()
        dc_assigned_counts = {pid: cnt for pid, cnt in dc_rows}
    else:
        dc_assigned_counts = {}

    return request.app.state.templates.TemplateResponse(
        request, "projects/list.html", {"projects": projects, "archived": archived,
         "proj_stats": proj_stats, "current_user": user, "can_create": can_create_project(user),
         "user_roles": user_roles, "unread_count": unread_count,
         "dc_assigned_counts": dc_assigned_counts})


@router.get("/new", response_class=HTMLResponse)
def new_project_form(request: Request, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    if not can_create_project(user):
        return RedirectResponse("/projects/", status_code=303)
    from core.models import User as _U
    all_users = db.query(_U).filter(_U.active == True).order_by(_U.display_name).all()
    # Source projects the user may copy documents from (admin / analyst on the source).
    sources = [
        p for p in db.query(Project).filter(Project.archived == False).order_by(Project.name).all()  # noqa: E712
        if get_project_role(db, user, p.id) in ("admin", "analyst")
    ]
    from packages.settings.services import model_pin_service as _pins
    from packages.settings.services.embedding_service import get_active_model_id, get_model_spec
    emb_id = get_active_model_id(db)
    model_defaults = {
        "embedding": (get_model_spec(emb_id) or {}).get("label", emb_id),
        "llm": "{backend} · {model}".format(**_pins.current_llm(db)),
    }
    return request.app.state.templates.TemplateResponse(
        request, "projects/new.html", {"data_context": "dash",
         "current_user": user, "all_users": all_users,
         "source_projects": [{"id": p.id, "name": p.name} for p in sources],
         "from_project": request.query_params.get("from", ""),
         "form_error": request.query_params.get("error", ""),
         "model_defaults": model_defaults,
         "unread_count": 0})


@router.get("/{project_id}/clone-sources")
def clone_sources(project_id: int, request: Request, db: Session = Depends(get_db)):
    """Collections and documents of a project that can seed a new project (new-project wizard)."""
    user = _require_user(request, db)
    if get_project_role(db, user, project_id) not in ("admin", "analyst"):
        return JSONResponse({"ok": False, "error": "forbidden"}, status_code=403)
    from packages.documents.services.project_clone_service import list_sources
    from packages.projects.services import project_carryover_service as carry
    try:
        return JSONResponse({"ok": True, **list_sources(db, project_id),
                             "components": carry.describe(db, project_id),
                             "not_carried": list(carry.NOT_CARRIED)})
    except LookupError:
        return JSONResponse({"ok": False, "error": "Project not found."}, status_code=404)


@router.post("/new")
def create_project(
    request: Request,
    name: str = Form(...),
    client: str = Form(""),
    description: str = Form(""),
    version_label: str = Form(""),
    wizard_members: str = Form("[]"),
    source_project_id: str = Form(""),
    clone_scope: str = Form("none"),
    source_collection_id: str = Form(""),
    source_document_ids: str = Form(""),
    source_collection_ids: str = Form(""),
    carry_components: str = Form(""),
    db: Session = Depends(get_db),
):
    user = _require_user(request, db)

    # Starting from another project's documents: validate access before creating anything.
    clone_source_id = None
    components = [c.strip() for c in carry_components.split(",") if c.strip()]
    if clone_scope != "none" or components:
        try:
            clone_source_id = int(source_project_id)
        except (TypeError, ValueError):
            return RedirectResponse(url="/projects/new?error=source", status_code=303)
        if get_project_role(db, user, clone_source_id) not in ("admin", "analyst"):
            return RedirectResponse(url="/projects/new?error=forbidden", status_code=303)

    from core.models import ProjectMember, User as _WU
    project = Project(
        name=name, client=client, description=description,
        version_label=version_label or None,
        owner_id=user.id if user else None,
    )
    db.add(project)
    db.flush()

    # Creator = project admin by default
    if user:
        db.add(ProjectMember(
            project_id=project.id,
            user_id=user.id,
            role="admin",
            granted_by=user.id,
            granted_at=utcnow(),
            notes="Project creator",
        ))

    # Members added via wizard — strict validation; any project role, as in Settings → Members (PA-R6)
    from core.models import PROJECT_MEMBER_ROLES
    valid_ids = {u.id for u in db.query(_WU.id).filter(_WU.active == True).all()}
    for m in safe_json_field(wizard_members, default=[], expect_type=list):
        try:
            uid  = int(m.get("user_id", 0))
            role = m.get("role", "analyst")
            if uid and uid != user.id and uid in valid_ids and role in PROJECT_MEMBER_ROLES:
                db.add(ProjectMember(
                    project_id=project.id, user_id=uid, role=role,
                    granted_by=user.id, granted_at=utcnow(),
                    notes="Added via wizard",
                ))
        except (ValueError, TypeError) as _e:
            logger.warning("create_project: invalid wizard member entry %s: %s", m, _e)

    # Activate all L2 DOM nodes by default (no drill-down)
    l2_nodes = db.query(DOMNode).filter(DOMNode.level == "l2_capability").all()
    for node in l2_nodes:
        db.add(DOMActivation(
            project_id=project.id,
            dom_node_id=node.id,
            active=True,
            drill_down=False,
            driver="baseline",
            created_by=user.id if user else None,
        ))

    if user:
        log_action(db, user, "created",
                   f"Created project '{name}' for client '{client or 'N/A'}'",
                   entity_type="project", entity_id=str(project.id), project_id=project.id)

    # Activate default glossary domains (DOM)
    from packages.glossary.services.domain_service import ensure_project_default_domains
    ensure_project_default_domains(db, project.id)

    # Seed DOM glossary terms from OWL taxonomy (FR-01-02)
    try:
        from packages.glossary.services.glossary_seed_service import seed_glossary_from_owl
        seed_glossary_from_owl(db, project.id)
    except Exception as _seed_e:
        logger.warning("glossary_seed: failed on project creation: %s", _seed_e)

    if clone_source_id is not None:
        from urllib.parse import quote
        from packages.projects.services import project_carryover_service as carry
        try:
            doc_ids = [int(x) for x in source_document_ids.split(",") if x.strip()]
            result = carry.carry_over(
                db, source_project_id=clone_source_id, target_project=project, user=user,
                components=components, document_scope=clone_scope,
                collection_id=int(source_collection_id) if source_collection_id.strip() else None,
                document_ids=doc_ids,
                collection_ids=[int(x) for x in source_collection_ids.split(",") if x.strip()],
            )
        except (ValueError, LookupError) as exc:
            db.rollback()       # the half-created project goes away with it
            logger.info("create_project: carry-over refused: %s", exc)
            return RedirectResponse(url=f"/projects/new?from={clone_source_id}&error=clone", status_code=303)
        recap = carry.summarize(result)
        if user:
            log_action(db, user, "created",
                       f"Started '{name}' from project {clone_source_id}: {recap or 'nothing carried over'}",
                       entity_type="project", entity_id=str(project.id), project_id=project.id)
        db.commit()
        docs = result["documents"] or {"copied": 0, "skipped_duplicates": 0, "missing_files": []}
        return RedirectResponse(
            url=(f"/projects/{project.id}/documents?msg=cloned&count={docs['copied']}"
                 f"&dup={docs['skipped_duplicates']}&missing={len(docs['missing_files'])}"
                 f"&carried={quote(recap)}"),
            status_code=303,
        )

    db.commit()
    return RedirectResponse(url=f"/projects/{project.id}", status_code=303)


def _reader_actions(db, project_id: int, t, tensions_active: int) -> list:
    """RC-R4: what a Reader can do on the dashboard — read and export, never arbitrate."""
    from core.models.decisions import CadencedReview
    p = f"/projects/{project_id}"
    out = []
    last = (db.query(CadencedReview).filter(CadencedReview.project_id == project_id,
                                            CadencedReview.status.in_(("published", "presented", "closed")))
            .order_by(CadencedReview.updated_at.desc()).first())
    if last is not None:
        out.append({"priority": "high", "icon": "▣", "label": t("Read the latest published review"),
                    "detail": last.review_label, "url": f"{p}/decisions/reviews/{last.id}", "badge": ""})
    out.append({"priority": "medium", "icon": "▲", "label": t("Read the ExCom synthesis"),
                "detail": t("Business targets, capabilities and risks; PDF and PowerPoint exports."),
                "url": f"{p}/excom", "badge": ""})
    out.append({"priority": "medium", "icon": "★", "label": t("See what the evidence work produced"),
                "detail": t("Levels confirmed or changed, contradictions settled, decisions fed."),
                "url": f"{p}/value", "badge": ""})
    if tensions_active > 0:
        out.append({"priority": "low", "icon": "⚡", "label": t("%(n)d active tension(s)") % {"n": tensions_active},
                    "detail": t("Contradictions between validated signals: the topics to raise at the next committee."),
                    "url": f"{p}/documents/tensions", "badge": str(tensions_active)})
    return out


def _next_best_actions(db, project_id: int, t, sig_proposed: int, tensions_active: int, all_cases: list,
                       drift_open: int) -> list:
    """Next Best Actions of the project dashboard (R-UX-2), each opening the item itself (R2 of the
    analyst-journey review): the signal in its run review, the analyst's inbox, the case with options ready."""
    from core.models import Signal
    next_best_actions = []
    # ── Next Best Actions (R-UX-2) ────────────────────────────────────────
    # Priority 1 — signals with high readiness score and no active case
    try:
        from packages.decisions.services.signal_scoring_service import get_case_ready_signals
        ready = get_case_ready_signals(db, project_id)
        # deep links (R2 of the analyst-journey review): each action opens the signal in its run review,
        # where the "decision case" button is
        _run_of = dict(db.query(Signal.id, Signal.analysis_run_id)
                       .filter(Signal.id.in_([r.signal_id for r in ready] or [0])).all())

        def _sig_url(sid):
            run = _run_of.get(sid)
            return (f"/projects/{project_id}/documents/analysis/{run}/review#sig-{sid}" if run
                    else f"/projects/{project_id}/decisions")
        alerts = [r for r in ready if r.level == "alert"][:3]
        suggests = [r for r in ready if r.level == "suggest"][:2]
        for r in alerts:
            next_best_actions.append({
                "priority": "high",
                "icon": "🔴",
                "label": t("Signal ready for Decision Case"),
                "detail": (r.signal_snippet[:80] + "…") if len(r.signal_snippet) > 80 else r.signal_snippet,
                "url": _sig_url(r.signal_id),
                "badge": f"Score {r.score}",
            })
        for r in suggests[:max(0, 3 - len(alerts))]:
            next_best_actions.append({
                "priority": "medium",
                "icon": "🟡",
                "label": t("Signal suggested for Decision Case"),
                "detail": (r.signal_snippet[:80] + "…") if len(r.signal_snippet) > 80 else r.signal_snippet,
                "url": _sig_url(r.signal_id),
                "badge": f"Score {r.score}",
            })
    except Exception as _e:
        logging.getLogger("strada.projects").debug("dashboard: recent activity item skipped: %s", _e)

    # Priority 2 — proposed signals awaiting analyst validation
    if sig_proposed > 0:
        next_best_actions.append({
            "priority": "medium",
            "icon": "📋",
            "label": t("%(n)d signal(s) awaiting validation") % {"n": sig_proposed},
            "detail": t("Signals detected by the LLM not yet arbitrated by the analyst."),
            "url": f"/projects/{project_id}/my-workspace",
            "badge": str(sig_proposed),
        })

    # Priority 3 — active tensions without a decision case
    if tensions_active > 0:
        next_best_actions.append({
            "priority": "medium",
            "icon": "⚡",
            "label": t("%(n)d active tension(s)") % {"n": tensions_active},
            "detail": t("Contradictions between validated signals — may require a Decision Case."),
            "url": f"/projects/{project_id}/my-workspace",
            "badge": str(tensions_active),
        })

    # Priority 4 — open drift events
    if drift_open > 0:
        next_best_actions.append({
            "priority": "high",
            "icon": "🔄",
            "label": t("%(n)d unresolved drift(s) detected") % {"n": drift_open},
            "detail": t("Active Decision Cases have drifts requiring re-evaluation."),
            "url": f"/projects/{project_id}/decisions",
            "badge": str(drift_open),
        })

    # Priority 5 — cases in options_ready awaiting validation
    cases_options_ready = sum(1 for c in all_cases if c.status == "options_ready")
    _ready_case = next((c.id for c in all_cases if c.status == "options_ready"), None)
    if cases_options_ready > 0:
        next_best_actions.append({
            "priority": "medium",
            "icon": "✅",
            "label": t("%(n)d decision case(s) with options ready") % {"n": cases_options_ready},
            "detail": t("Options generated and evaluated — HITL arbitration required."),
            "url": (f"/projects/{project_id}/decisions/{_ready_case}" if cases_options_ready == 1
                    else f"/projects/{project_id}/my-workspace"),
            "badge": str(cases_options_ready),
        })

    # Cap at 5 actions, high priority first
    _priority_order = {"high": 0, "medium": 1, "low": 2}
    next_best_actions.sort(key=lambda a: _priority_order.get(a["priority"], 9))
    next_best_actions = next_best_actions[:5]
    return next_best_actions


def _home_of(db: Session, user, project_id: int, role: str) -> Optional[str]:
    """Where each profile lands on a project; the overview stays one click away (?overview=1). None: the overview, for
    the STRADA admin, who watches every project."""
    from core.auth import is_project_cdo
    if role == "admin":
        return None if getattr(user, "role", "") == "admin" else "admin-workspace"
    if role == "semantic_engineer":
        return "vocabulary-work"
    if role == "analyst" or is_project_cdo(db, user, project_id):          # a CDO: what waits for their signature
        return "my-workspace"
    return "excom"                                                         # a Reader reads the synthesis first


@router.get("/{project_id}", response_class=HTMLResponse)
def project_dashboard(request: Request, project_id: int, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    project = db.get(Project, project_id)
    if not project:
        return HTMLResponse("Project not found", status_code=404)
    user_project_role = get_project_role(db, user, project_id)
    if user_project_role is None:
        return HTMLResponse("Access to this project is not authorised.", status_code=403)
    if "overview" not in request.query_params:
        home = _home_of(db, user, project_id, user_project_role)
        if home:
            return RedirectResponse(f"/projects/{project_id}/{home}", status_code=303)

    counts = {}
    for level in ("business_target", "critical_capability", "business_process", "realization"):
        counts[level] = (
            db.query(ProjectNode)
            .filter(ProjectNode.project_id == project_id, ProjectNode.level == level)
            .count()
        )

    dom_count = (
        db.query(DOMActivation)
        .filter(DOMActivation.project_id == project_id, DOMActivation.active == True)
        .count()
    )

    edge_count = (
        db.query(ProjectEdge)
        .filter(ProjectEdge.project_id == project_id)
        .count()
    )

    # KPI: matrix coverage per matrix type
    matrix_stats = {}
    MATRIX_DEFS = {
        "bt_cc": {"src": "business_target", "tgt": "critical_capability", "type": "IMP"},
        "cc_bp": {"src": "critical_capability", "tgt": "business_process", "type": "ICT"},
        "bp_dc": {"src": "business_process", "tgt": "dom_node", "type": "ICT"},
        "dc_re": {"src": "dom_node", "tgt": "realization", "type": "IDF"},
    }
    for mkey, mdef in MATRIX_DEFS.items():
        if mdef["src"] == "dom_node":
            src_count = dom_count
        else:
            src_count = counts.get(mdef["src"], 0)
        if mdef["tgt"] == "dom_node":
            tgt_count = dom_count
        else:
            tgt_count = counts.get(mdef["tgt"], 0)
        total_cells = src_count * tgt_count
        scored = db.query(ProjectEdge).filter(
            ProjectEdge.project_id == project_id,
            ProjectEdge.matrix_type == mdef["type"],
        ).count()
        matrix_stats[mkey] = {
            "scored": scored,
            "total": total_cells,
            "pct": round(scored / total_cells * 100) if total_cells > 0 else 0,
        }

    # ── R-UX-1 / R-UX-2 — Pulse data ─────────────────────────────────────────
    # Build the DOM-DL Decision Loop counters and Next Best Actions in one pass.
    pulse = {}
    next_best_actions = []
    t = _get_t(_get_lang(request))
    try:
        from core.models import (
            Signal, SignalTension, DecisionCase, DriftEvent,
        )

        # Signals
        sig_total     = db.query(Signal).filter(Signal.project_id == project_id, Signal.temporal_status != "superseded").count()
        sig_proposed  = db.query(Signal).filter(Signal.project_id == project_id, Signal.status == "proposed", Signal.temporal_status != "superseded").count()
        sig_validated = db.query(Signal).filter(Signal.project_id == project_id, Signal.status == "validated", Signal.temporal_status != "superseded").count()

        # Tensions
        tensions_active = db.query(SignalTension).filter(
            SignalTension.project_id == project_id,
            SignalTension.status == "active",
        ).count()

        # Decision Cases by status group
        all_cases = db.query(DecisionCase).filter(DecisionCase.project_id == project_id).all()
        cases_open       = sum(1 for c in all_cases if c.status in ("draft", "qualified", "options_ready"))
        cases_executing  = sum(1 for c in all_cases if c.status == "executing")
        cases_monitoring = sum(1 for c in all_cases if c.status == "monitoring")
        cases_closed     = sum(1 for c in all_cases if c.status in ("closed", "validated", "abandoned"))

        # Drift
        drift_open = db.query(DriftEvent).filter(
            DriftEvent.case_id.in_([c.id for c in all_cases]),
            DriftEvent.status.in_(["detected", "assessed"]),
        ).count() if all_cases else 0

        pulse = {
            "signals": {
                "total":     sig_total,
                "proposed":  sig_proposed,
                "validated": sig_validated,
            },
            "tensions":   {"active": tensions_active},
            "cases": {
                "open":       cases_open,
                "executing":  cases_executing,
                "monitoring": cases_monitoring,
                "closed":     cases_closed,
                "total":      len(all_cases),
            },
            "drift":      {"open": drift_open},
        }

        if user_project_role in ("admin", "analyst"):
            next_best_actions = _next_best_actions(db, project_id, t, sig_proposed, tensions_active, all_cases,
                                                   drift_open)
        else:
            next_best_actions = _reader_actions(db, project_id, t, tensions_active)

    except Exception as _pulse_err:
        logging.getLogger("strada.projects").debug("Pulse data skipped: %s", _pulse_err)

    # Recent audit entries
    from core.models import AuditLog
    recent_activity = (
        db.query(AuditLog)
        .filter(AuditLog.project_id == project_id)
        .order_by(AuditLog.timestamp.desc())
        .limit(5)
        .all()
    )

    from core.models import User
    users = db.query(User).filter(User.active == True).all()

    # Glossary domains
    from core.models import ProjectGlossaryDomain, GlossaryTerm
    project_domains_rows = db.query(ProjectGlossaryDomain).filter(
        ProjectGlossaryDomain.project_id == project_id
    ).all()
    project_domains = [r.domain for r in project_domains_rows]

    # Domain catalog with term counts
    from sqlalchemy import func as sqlfunc
    all_domain_counts = (
        db.query(GlossaryTerm.domain, sqlfunc.count(GlossaryTerm.id))
        .filter(GlossaryTerm.domain != None, GlossaryTerm.domain != "",
                GlossaryTerm.principal_term_id == None)
        .group_by(GlossaryTerm.domain)
        .all()
    )
    domain_catalog = {d: c for d, c in all_domain_counts}
    available_domains = [
        {"domain": d, "term_count": c}
        for d, c in sorted(domain_catalog.items())
        if d not in project_domains
    ]
    active_domains_info = [
        {"domain": d, "term_count": domain_catalog.get(d, 0), "is_system": d == "DOM"}
        for d in sorted(project_domains)
    ]

    response = request.app.state.templates.TemplateResponse(
        request, "projects/dashboard.html",
        {
            "data_context": "org",
            "project": project,
            "counts": counts,
            "dom_count": dom_count,
            "edge_count": edge_count,
            "matrix_stats": matrix_stats,
            "recent_activity": recent_activity,
            "current_user": user,
            "users": users,
            "project_domains": active_domains_info,
            "available_domains": available_domains,
            "corpus_run_timeout": int(get_setting(db, f"project:{project_id}:corpus_run_timeout", "60")),
            "user_project_role": user_project_role,
            "unread_count": get_unread_notification_count(db, user.id),
            "pulse": pulse,
            "next_best_actions": next_best_actions,
        }
    )
    # Set cookie for "back to project" feature in glossary
    response.set_cookie("last_project_id", str(project_id), max_age=86400)  # 24h
    return response


# ── Project Analysis Settings ──


@router.get("/{project_id}/settings", response_class=HTMLResponse)
def project_settings_page(request: Request, project_id: int, db: Session = Depends(get_db)):
    """Project Settings page — tabbed UI (General, Members, Glossary, Doc Types, Analysis, Email, Danger)."""
    user = _require_user(request, db)
    project = db.get(Project, project_id)
    if not project:
        return HTMLResponse("Project not found", status_code=404)

    from core.models import User, ProjectMember, ProjectGlossaryDomain, GlossaryTerm, PROJECT_MEMBER_ROLES
    from sqlalchemy import func as sqlfunc
    from packages.email_ingestion.services.config_service import (
        get_project_config as _ei_proj_cfg,
        is_project_enabled as _ei_enabled,
        user_can as _ei_user_can,
    )
    # doc_type_count resolved inline below

    # Users
    all_users = db.query(User).filter(User.active == True).order_by(User.username).all()
    members = db.query(ProjectMember).filter(ProjectMember.project_id == project_id).all()
    membership_map = {m.user_id: m.role for m in members}
    member_roles = PROJECT_MEMBER_ROLES

    # Glossary
    project_domains_rows = db.query(ProjectGlossaryDomain).filter(
        ProjectGlossaryDomain.project_id == project_id
    ).all()
    project_domains_list = [r.domain for r in project_domains_rows]
    all_domain_counts = (
        db.query(GlossaryTerm.domain, sqlfunc.count(GlossaryTerm.id))
        .filter(GlossaryTerm.domain != None, GlossaryTerm.domain != "",
                GlossaryTerm.principal_term_id == None)
        .group_by(GlossaryTerm.domain).all()
    )
    domain_catalog = {d: c for d, c in all_domain_counts}
    available_domains = [
        {"domain": d, "term_count": c}
        for d, c in sorted(domain_catalog.items())
        if d not in project_domains_list
    ]
    project_domains_info = [
        {"domain": d, "term_count": domain_catalog.get(d, 0), "is_system": d == "DOM"}
        for d in sorted(project_domains_list)
    ]

    # Doc types
    try:
        from packages.documents.services.project_doc_type_service import list_project_types
        doc_types = list_project_types(db, project_id=project_id)
        doc_type_count = len(doc_types)
    except Exception as _e:
        logger.debug("project_dashboard: doc_type_count unavailable for project %d: %s", project_id, _e)
        doc_type_count = 0

    # Analysis
    corpus_run_timeout = int(get_setting(db, f"project:{project_id}:corpus_run_timeout", "60"))

    # HS PPSD Weights (FR-04-03)
    _hs_raw = get_setting(db, f"project:{project_id}:hs_ppsd_weights", "")
    try:
        hs_weights = json.loads(_hs_raw) if _hs_raw else {"people": 0.25, "process": 0.25, "system": 0.25, "data": 0.25}
    except Exception:
        hs_weights = {"people": 0.25, "process": 0.25, "system": 0.25, "data": 0.25}

    # Email ingestion
    ei_enabled  = _ei_enabled(db, project_id)
    ei_proj_cfg = _ei_proj_cfg(db, project_id)

    # Collection Runs (v0.30 — Temporal periods)
    from packages.collection_runs.services.collection_run_service import (
        list_runs as _list_runs,
        get_baseline_run as _get_baseline_run,
    )
    collection_runs  = _list_runs(db, project_id=project_id)
    baseline_run     = _get_baseline_run(db, project_id=project_id)

    # Data Scopes — DC anchors actifs sur ce projet + DOM levels
    active_dc_anchors = [
        act.dom_node_id
        for act in db.query(DOMActivation)
        .filter(DOMActivation.project_id == project_id, DOMActivation.active == True)
        .order_by(DOMActivation.dom_node_id)
        .all()
    ]
    DOM_LEVELS = ["BT", "CC", "BP", "DC", "RE"]

    active_tab = request.query_params.get("tab", "general")
    msg        = request.query_params.get("msg")

    return request.app.state.templates.TemplateResponse(
        request, "projects/settings.html", {
            "current_user":      user,
            "project":           project,
            "users":             all_users,
            "all_users":         all_users,
            "membership_map":    membership_map,
            "cdo_ids":           {m.user_id for m in members if m.is_cdo},
            "member_roles":      member_roles,
            "project_domains":   project_domains_info,
            "available_domains": available_domains,
            "doc_type_count":    doc_type_count,
            "corpus_run_timeout": corpus_run_timeout,
            "hs_weights":        hs_weights,
            "ei_enabled":        ei_enabled,
            "flux":              _flux_state(db, project_id),
            "ei_proj_cfg":       ei_proj_cfg,
            "ei_can":            {a: _ei_user_can(db, project_id, user.id, a) for a in ("configure", "view_log")},
            "collection_runs":   collection_runs,
            "baseline_run":      baseline_run,
            "active_tab":        active_tab,
            "msg":               msg,
            "active_dc_anchors": active_dc_anchors,
            "dom_levels":        DOM_LEVELS,
        })

@router.post("/{project_id}/settings/periods/{run_id}/update")
async def update_collection_run(
    request: Request,
    project_id: int,
    run_id: int,
    db: Session = Depends(get_db),
):
    """Update a CollectionRun — label, dates, description, status."""
    _require_user(request, db)
    from packages.collection_runs.services.collection_run_service import get_run

    run = get_run(db, project_id=project_id, run_id=run_id)
    if not run:
        return JSONResponse({"error": "Not found"}, status_code=404)

    try:
        form = await request.form()
        if "period_label" in form:
            label = (form.get("period_label") or "").strip()[:100]
            if label:
                run.period_label = label
        if "period_start" in form:
            run.period_start = (form.get("period_start") or "").strip()[:20] or None
        if "period_end" in form:
            run.period_end = (form.get("period_end") or "").strip()[:20] or None
        if "description" in form:
            run.description = (form.get("description") or "").strip()[:500] or None
        if "status" in form:
            status = form.get("status")
            if status in ("draft", "active", "closed"):
                run.status = status

        db.commit()
        return JSONResponse({"ok": True, "period_label": run.period_label})
    except Exception:
        db.rollback()
        logging.getLogger("strada.projects").exception(
            "update_collection_run failed run=%d", run_id
        )
        return JSONResponse({"error": "Update failed"}, status_code=500)


@router.post("/{project_id}/settings/periods/{run_id}/delete")
def delete_collection_run(
    request: Request,
    project_id: int,
    run_id: int,
    db: Session = Depends(get_db),
):
    """Delete a CollectionRun (only if not baseline and has no nodes/signals)."""
    _require_user(request, db)
    from packages.collection_runs.services.collection_run_service import get_run
    from core.cascade import delete_object
    from core.models import AnalysisRun, ProjectDocument, ProjectNode, Signal

    run = get_run(db, project_id=project_id, run_id=run_id)
    if not run:
        return JSONResponse({"error": "Not found"}, status_code=404)
    if run.is_baseline:
        return JSONResponse(
            {"error": "Cannot delete the baseline run — edit its dates instead."},
            status_code=400
        )

    # Safety check: refuse if nodes or signals are attached
    node_count = db.query(ProjectNode).filter(
        ProjectNode.collection_run_id == run_id
    ).count()
    signal_count = db.query(Signal).filter(
        Signal.collection_run_id == run_id
    ).count()
    doc_count = db.query(ProjectDocument.id).filter(ProjectDocument.collection_run_id == run_id).count()
    run_count = db.query(AnalysisRun.id).filter(AnalysisRun.collection_run_id == run_id).count()
    if node_count or signal_count or doc_count or run_count:
        return JSONResponse(
            {"error": f"Run has {node_count} nodes, {signal_count} signals, {doc_count} documents and "
                      f"{run_count} corpus runs attached — reassign them first."},
            status_code=400
        )

    try:
        delete_object(db, run)
        db.commit()
        return JSONResponse({"ok": True})
    except Exception:
        db.rollback()
        logging.getLogger("strada.projects").exception(
            "delete_collection_run failed run=%d", run_id
        )
        return JSONResponse({"error": "Delete failed"}, status_code=500)


@router.post("/{project_id}/settings/periods/new")
async def create_collection_run_from_settings(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
):
    """Create a new CollectionRun from the Settings → Periods tab."""
    user = _require_user(request, db)
    from packages.collection_runs.services.collection_run_service import create_run

    try:
        form = await request.form()
        period_label = (form.get("period_label") or "").strip()[:100]
        if not period_label:
            return JSONResponse({"error": "period_label is required"}, status_code=400)

        run = create_run(
            db,
            project_id   = project_id,
            period_label = period_label,
            run_type     = (form.get("run_type") or "incremental"),
            description  = (form.get("description") or "").strip()[:500] or None,
            period_start = (form.get("period_start") or "").strip()[:20] or None,
            period_end   = (form.get("period_end") or "").strip()[:20] or None,
            created_by   = user.id,
        )
        db.commit()
        return JSONResponse({"ok": True, "id": run.id, "period_label": run.period_label})
    except Exception:
        db.rollback()
        logging.getLogger("strada.projects").exception(
            "create_collection_run_from_settings failed project=%d", project_id
        )
        return JSONResponse({"error": "Creation failed"}, status_code=500)


@router.post("/{project_id}/settings/analysis")
def save_analysis_settings(
    request: Request,
    project_id: int,
    corpus_run_timeout: int = Form(60),
    db: Session = Depends(get_db),
):
    """Save project-level analysis settings (e.g. corpus run timeout)."""
    user = _require_user(request, db)
    project = db.get(Project, project_id)
    if not project:
        return HTMLResponse("Project not found", status_code=404)
    # Clamp to sane range
    timeout = max(5, min(480, corpus_run_timeout))
    set_setting(db, f"project:{project_id}:corpus_run_timeout", str(timeout), user_id=user.id)
    db.commit()
    log_action(db, user, "updated", f"Set corpus run timeout to {timeout} min",
               entity_type="project", entity_id=str(project_id), project_id=project_id)
    db.commit()
    return RedirectResponse(url=f"/projects/{project_id}/settings?tab=analysis&msg=saved", status_code=303)


# ── Edit project metadata ──

@router.post("/{project_id}/edit")
def edit_project(
    request: Request,
    project_id: int,
    name: str = Form(...),
    client: str = Form(""),
    description: str = Form(""),
    owner_id: int = Form(0),
    version_label: str = Form(""),
    db: Session = Depends(get_db),
):
    user = _require_user(request, db)
    project = db.get(Project, project_id)
    if not project:
        return HTMLResponse("Not found", status_code=404)

    changes = []
    if project.name != name:
        changes.append(f"name → '{name}'")
        project.name = name
    if project.client != client:
        changes.append(f"client → '{client}'")
        project.client = client
    if project.description != description:
        changes.append("description updated")
        project.description = description
    if owner_id and project.owner_id != owner_id:
        project.owner_id = owner_id
        changes.append(f"owner → user #{owner_id}")
    if project.version_label != version_label:
        project.version_label = version_label
        changes.append(f"version → '{version_label}'")

    if user and changes:
        log_action(db, user, "updated",
                   f"Updated project: {', '.join(changes)}",
                   entity_type="project", entity_id=str(project_id), project_id=project_id)
    db.commit()
    return RedirectResponse(url=f"/projects/{project_id}", status_code=303)


# ── Delete project ──

@router.post("/{project_id}/delete")
def delete_project(request: Request, project_id: int, db: Session = Depends(get_db)):
    user = _require_user(request, db)
    project = db.get(Project, project_id)
    if not project:
        return RedirectResponse(url="/projects/", status_code=303)

    name = project.name
    from packages.projects.services.project_service import delete_project as _delete_project
    _delete_project(db, project)          # single implementation (metadata-driven)

    if user:
        log_action(db, user, "deleted", f"Deleted project '{name}' and all data",
                   entity_type="project", entity_id=str(project_id))
    return RedirectResponse(url="/projects/", status_code=303)


# ── Clone (version) project ──

@router.post("/{project_id}/clone")
def clone_project(
    request: Request,
    project_id: int,
    new_name: str = Form(""),
    new_version: str = Form(""),
    db: Session = Depends(get_db),
):
    user = _require_user(request, db)
    source = db.get(Project, project_id)
    if not source:
        return RedirectResponse(url="/projects/", status_code=303)

    clone = Project(
        name=new_name or f"{source.name} (copy)",
        client=source.client,
        description=source.description,
        owner_id=user.id if user else source.owner_id,
        version_label=new_version or f"from v{source.version_label or '?'}",
    )
    db.add(clone)
    db.flush()

    # Clone activations
    for act in db.query(DOMActivation).filter(DOMActivation.project_id == project_id).all():
        db.add(DOMActivation(
            project_id=clone.id, dom_node_id=act.dom_node_id,
            active=act.active, drill_down=act.drill_down, driver=act.driver,
        ))

    # Clone nodes (map old → new IDs)
    node_map = {}
    for node in db.query(ProjectNode).filter(ProjectNode.project_id == project_id).order_by(ProjectNode.id).all():
        new_node = ProjectNode(
            project_id=clone.id, level=node.level, name=node.name,
            description=node.description, sort_order=node.sort_order,
            current_level=node.current_level, current_note=node.current_note,
            target_level=node.target_level, target_note=node.target_note,
            parent_id=node_map.get(node.parent_id), external_ref=node.external_ref,
        )
        db.add(new_node)
        db.flush()
        node_map[node.id] = new_node.id

    # Clone edges
    for edge in db.query(ProjectEdge).filter(ProjectEdge.project_id == project_id).all():
        new_src = str(node_map.get(int(edge.source_id), edge.source_id)) if edge.source_type == "project_node" else edge.source_id
        new_tgt = str(node_map.get(int(edge.target_id), edge.target_id)) if edge.target_type == "project_node" else edge.target_id
        db.add(ProjectEdge(
            project_id=clone.id,
            source_type=edge.source_type, source_id=new_src,
            target_type=edge.target_type, target_id=new_tgt,
            matrix_type=edge.matrix_type,
            impact=edge.impact, impact_note=edge.impact_note,
            current_level=edge.current_level, current_note=edge.current_note,
            target_level=edge.target_level, target_note=edge.target_note,
            fulfillment=edge.fulfillment, fulfillment_note=edge.fulfillment_note,
        ))

    if user:
        log_action(db, user, "created",
                   f"Cloned project '{source.name}' → '{clone.name}' (version: {clone.version_label})",
                   entity_type="project", entity_id=str(clone.id), project_id=clone.id)
    db.commit()
    return RedirectResponse(url=f"/projects/{clone.id}", status_code=303)




# ── FR-04-03: HS PPSD Weights API ────────────────────────────────────────────

_HS_WEIGHT_KEY = "project:{pid}:hs_ppsd_weights"
_HS_DIMS = ("people", "process", "system", "data")
_HS_DEFAULT = {d: 0.25 for d in _HS_DIMS}


@api_router.get("/api/v1/projects/{project_id}/settings/hs-weights")
def get_hs_weights(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
):
    """Return current PPSD Health Score weights for this project."""
    user = _require_user(request, db)
    key = _HS_WEIGHT_KEY.format(pid=project_id)
    raw = get_setting(db, key, default="")
    if raw:
        try:
            weights = json.loads(raw)
        except Exception:
            weights = dict(_HS_DEFAULT)
    else:
        weights = dict(_HS_DEFAULT)
    return JSONResponse({"ok": True, "weights": weights})


@api_router.post("/api/v1/projects/{project_id}/settings/hs-weights")
async def save_hs_weights(
    request: Request,
    project_id: int,
    db: Session = Depends(get_db),
):
    """Save PPSD Health Score weights for this project."""
    user = _require_user(request, db)
    project = db.get(Project, project_id)
    if not project:
        return JSONResponse({"ok": False, "error": "Project not found"}, status_code=404)

    try:
        body = await request.json()
        weights = body.get("weights", {})
        if not isinstance(weights, dict):
            raise ValueError("weights must be an object")
    except Exception:
        return JSONResponse({"ok": False, "error": "Invalid JSON"}, status_code=400)

    # Validate
    errors = []
    cleaned = {}
    for dim in _HS_DIMS:
        v = weights.get(dim, 0.25)
        try:
            v = float(v)
        except (TypeError, ValueError):
            errors.append(f"Invalid value for {dim}")
            continue
        if not (0.0 <= v <= 1.0):
            errors.append(f"{dim} must be between 0.0 and 1.0")
        cleaned[dim] = round(v, 4)

    if errors:
        return JSONResponse({"ok": False, "error": "; ".join(errors)}, status_code=422)

    total = sum(cleaned.values())
    if abs(total - 1.0) > 0.02:
        return JSONResponse(
            {"ok": False, "error": f"Weights must sum to 1.0 (got {total:.3f})"},
            status_code=422,
        )

    # Normalise to exactly 1.0
    if total != 1.0:
        cleaned = {k: round(v / total, 4) for k, v in cleaned.items()}

    key = _HS_WEIGHT_KEY.format(pid=project_id)
    set_setting(db, key, json.dumps(cleaned), user_id=user.id)
    db.commit()
    log_action(
        db, user, "updated",
        f"HS PPSD weights updated: {cleaned}",
        entity_type="project", entity_id=str(project_id), project_id=project_id,
    )
    db.commit()
    return JSONResponse({"ok": True, "weights": cleaned})


# ── P7: Catalogue drift compliance endpoints ─────────────────────────────────

@api_router.get("/api/v1/projects/{project_id}/catalogue-drift/compliance")
def api_catalogue_drift_compliance(
    project_id: int,
    request: Request,
    db: Session = Depends(get_db),
):
    """
    Admin compliance view — stale edges grouped by node, with revalidation status.
    Accessible to admin and analyst roles.
    """
    from core.auth import get_current_user, get_project_role
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"ok": False, "error": "Not authenticated"}, status_code=401)
    role = get_project_role(db, user, project_id)
    if role not in ("admin", "analyst"):
        return JSONResponse({"ok": False, "error": "Insufficient role"}, status_code=403)

    from packages.decisions.services.catalogue_drift_service import (
        get_stale_edges_for_project,
    )
    from core.models import ProjectNode

    stale_edges = get_stale_edges_for_project(db, project_id=project_id)

    # Group by stale_reason (node_scope_change:<node_id>)
    groups: dict = {}
    for e in stale_edges:
        reason = e.get("stale_reason", "unknown")
        if reason not in groups:
            node_id_str = reason.split(":")[-1] if ":" in reason else ""
            node_name   = node_id_str
            if node_id_str.isdigit():
                n = db.query(ProjectNode).filter(
                    ProjectNode.id == int(node_id_str)
                ).first()
                if n:
                    node_name = f"{n.level.upper()} — {n.name}"
                    last_change = n.last_catalogue_change
                    change_summary = n.catalogue_change_summary
                else:
                    last_change = None
                    change_summary = None
            else:
                last_change = None
                change_summary = None

            groups[reason] = {
                "node_id":        node_id_str,
                "node_label":     node_name,
                "last_change":    last_change.isoformat() if last_change else None,
                "change_summary": change_summary,
                "edges":          [],
                "edge_count":     0,
                "status":         "pending",
            }
        groups[reason]["edges"].append(e)
        groups[reason]["edge_count"] += 1

    compliance_items = list(groups.values())
    total_stale = sum(g["edge_count"] for g in compliance_items)

    return JSONResponse({
        "ok":              True,
        "total_stale":     total_stale,
        "affected_nodes":  len(compliance_items),
        "items":           compliance_items,
    })


@api_router.post("/api/v1/projects/{project_id}/catalogue-drift/clear-stale/{edge_id}")
def api_clear_stale_edge(
    project_id: int,
    edge_id: int,
    request: Request,
    db: Session = Depends(get_db),
):
    """Mark an edge as revalidated (no longer stale)."""
    from core.auth import get_current_user, get_project_role
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"ok": False, "error": "Not authenticated"}, status_code=401)
    role = get_project_role(db, user, project_id)
    if role not in ("admin", "analyst"):
        return JSONResponse({"ok": False, "error": "Insufficient role"}, status_code=403)

    from packages.decisions.services.catalogue_drift_service import clear_stale
    ok = clear_stale(db, edge_id=edge_id, project_id=project_id, user_id=user.id)
    if ok:
        db.commit()
    return JSONResponse({"ok": ok})


@api_router.get("/api/v1/projects/{project_id}/catalogue-drift/analyst-queue")
def api_analyst_drift_queue(
    project_id: int,
    request: Request,
    db: Session = Depends(get_db),
):
    """P6 — personal revalidation queue for the current analyst."""
    from core.auth import get_current_user
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"ok": False, "error": "Not authenticated"}, status_code=401)

    from packages.decisions.services.catalogue_drift_service import (
        get_analyst_drift_queue,
    )
    queue = get_analyst_drift_queue(db, project_id=project_id, user_id=user.id)
    return JSONResponse({"ok": True, **queue})


# ── Option D: Webhook configuration endpoints ─────────────────────────────────

@api_router.get("/api/v1/projects/{project_id}/webhooks")
def api_list_webhooks(
    project_id: int, request: Request, db: Session = Depends(get_db),
):
    from core.auth import get_current_user, get_project_role
    user = get_current_user(request, db)
    if not user: return JSONResponse({"ok": False, "error": "Not authenticated"}, status_code=401)
    if get_project_role(db, user, project_id) != "admin":
        return JSONResponse({"ok": False, "error": "Admin only"}, status_code=403)

    from core.models.citizenship.collaboration import ProjectWebhookConfig
    configs = db.query(ProjectWebhookConfig).filter(
        ProjectWebhookConfig.project_id == project_id
    ).all()
    return JSONResponse({"ok": True, "webhooks": [
        {"id": c.id, "name": c.name, "url": c.url, "platform": c.platform,
         "events": json.loads(c.events or "[]"), "enabled": c.enabled,
         "last_fired_at": c.last_fired_at.isoformat() if c.last_fired_at else None,
         "last_status": c.last_status}
        for c in configs
    ]})


@api_router.post("/api/v1/projects/{project_id}/webhooks")
async def api_create_webhook(
    project_id: int, request: Request, db: Session = Depends(get_db),
):
    from core.auth import get_current_user, get_project_role
    user = get_current_user(request, db)
    if not user: return JSONResponse({"ok": False, "error": "Not authenticated"}, status_code=401)
    if get_project_role(db, user, project_id) != "admin":
        return JSONResponse({"ok": False, "error": "Admin only"}, status_code=403)

    body = await request.json()
    if not str(body.get("url") or "").strip():
        return JSONResponse({"ok": False, "error": "url is required"}, status_code=400)
    from core.models.citizenship.collaboration import ProjectWebhookConfig
    cfg = ProjectWebhookConfig(
        project_id = project_id,
        name       = body.get("name", "Webhook"),
        url        = body["url"],
        secret     = body.get("secret", ""),
        platform   = body.get("platform", "generic"),
        events     = json.dumps(body.get("events", [])),
        enabled    = body.get("enabled", True),
    )
    db.add(cfg)
    db.commit()
    return JSONResponse({"ok": True, "id": cfg.id})


@api_router.delete("/api/v1/projects/{project_id}/webhooks/{webhook_id}")
def api_delete_webhook(
    project_id: int, webhook_id: int,
    request: Request, db: Session = Depends(get_db),
):
    from core.auth import get_current_user, get_project_role
    user = get_current_user(request, db)
    if not user: return JSONResponse({"ok": False, "error": "Not authenticated"}, status_code=401)
    if get_project_role(db, user, project_id) != "admin":
        return JSONResponse({"ok": False, "error": "Admin only"}, status_code=403)

    from core.models.citizenship.collaboration import ProjectWebhookConfig
    cfg = db.query(ProjectWebhookConfig).filter(
        ProjectWebhookConfig.id == webhook_id,
        ProjectWebhookConfig.project_id == project_id,
    ).first()
    if not cfg: return JSONResponse({"ok": False, "error": "Not found"}, status_code=404)
    db.delete(cfg)
    db.commit()
    return JSONResponse({"ok": True})


# ── Calibration LLM P2 ────────────────────────────────────────────────────────

@api_router.get("/api/v1/projects/{project_id}/ai-calibration")
def api_ai_calibration_report(
    project_id: int, request: Request, db: Session = Depends(get_db),
):
    """Return the LLM confidence calibration report for this project."""
    from core.auth import get_current_user, get_project_role
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"ok": False, "error": "Not authenticated"}, status_code=401)
    if get_project_role(db, user, project_id) not in ("admin", "analyst"):
        return JSONResponse({"ok": False, "error": "Insufficient role"}, status_code=403)

    from packages.matrices.services.ai_calibration_service import get_calibration_report
    report = get_calibration_report(db, project_id)
    return JSONResponse({"ok": True, **report})


@api_router.post("/api/v1/projects/{project_id}/ai-calibration/refresh")
def api_ai_calibration_refresh(
    project_id: int, request: Request, db: Session = Depends(get_db),
):
    """Force-recompute and persist calibration for this project."""
    from core.auth import get_current_user, get_project_role
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"ok": False, "error": "Not authenticated"}, status_code=401)
    if get_project_role(db, user, project_id) != "admin":
        return JSONResponse({"ok": False, "error": "Admin only"}, status_code=403)

    from packages.matrices.services.ai_calibration_service import apply_calibration
    calibration = apply_calibration(db, project_id)
    db.commit()
    return JSONResponse({"ok": True, "calibration": calibration})


# ── RACI summary endpoint (for Org RACI Sankey — DataViz Vague 3) ─────────────

@api_router.get("/api/v1/projects/{project_id}/citizenship/raci-summary")
def api_raci_summary(
    project_id: int, request: Request, db: Session = Depends(get_db),
):
    """Return flattened RACI entries for the Sankey diagram."""
    from core.auth import get_current_user
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"ok": False, "error": "Not authenticated"}, status_code=401)

    try:
        from core.models.citizenship import DCAccountability
        from core.models import DOMNode, ProjectNode, User

        rows = db.query(DCAccountability).filter(
            DCAccountability.project_id == project_id,
            DCAccountability.party_type == "user",
            DCAccountability.user_id.isnot(None),
        ).limit(200).all()

        entries = []
        for r in rows:
            dc_node = db.query(DOMNode).filter(DOMNode.id == r.dc_anchor_id).first()
            user_obj = db.query(User).filter(User.id == r.user_id).first()
            ou_name = None
            if hasattr(r, "org_unit_id") and r.org_unit_id:
                ou = db.query(ProjectNode).filter(ProjectNode.id == r.org_unit_id).first()
                ou_name = ou.name if ou else None

            entries.append({
                "dc_label":  dc_node.label_en if dc_node else r.dc_anchor_id,
                "ou_name":   ou_name or (user_obj.display_name or user_obj.username if user_obj else "Unknown"),
                "raci_role": r.role,
                "user_name": user_obj.display_name or user_obj.username if user_obj else None,
            })

        return JSONResponse({"ok": True, "entries": entries})
    except Exception as e:
        return JSONResponse({"ok": False, "error": internal_error_ref(e)}, status_code=500)


# ── My Realizations dashboard (Stakeholders RE P4) ───────────────────────────

@router.get("/{project_id}/my-realizations", response_class=HTMLResponse)
def my_realizations(
    request: Request, project_id: int, db: Session = Depends(get_db),
):
    """P4 — RE dashboard for PM/Architect/BO/Sponsor: RE they are assigned to."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=302)

    project = db.query(Project).filter(Project.id == project_id).first()
    if not project:
        return HTMLResponse("Project not found", status_code=404)

    role = get_project_role(db, user, project_id)
    if role is None:
        return HTMLResponse("Access to this project is not authorised.", status_code=403)

    uid = user.id

    # RE nodes where the current user is assigned as any stakeholder role
    # NOTE: level is "realization" in ProjectNode, not "re"
    re_nodes = db.query(ProjectNode).filter(
        ProjectNode.project_id == project_id,
        ProjectNode.level      == "realization",
        (
            (ProjectNode.re_project_manager_id == uid) |
            (ProjectNode.re_architect_id       == uid) |
            (ProjectNode.re_business_owner_id  == uid) |
            (ProjectNode.re_sponsor_id         == uid)
        ),
    ).order_by(ProjectNode.name).all()

    def _role(n):
        roles = []
        if n.re_project_manager_id == uid: roles.append("Project Manager")
        if n.re_architect_id       == uid: roles.append("Architect")
        if n.re_business_owner_id  == uid: roles.append("Business Owner")
        if n.re_sponsor_id         == uid: roles.append("Sponsor")
        return ", ".join(roles)

    re_enriched = [{"node": n, "role": _role(n)} for n in re_nodes]

    # Unread notifications for this user related to RE
    from core.models.citizenship.collaboration import ProjectNotification
    notifs = db.query(ProjectNotification).filter(
        ProjectNotification.project_id  == project_id,
        ProjectNotification.recipient_id == uid,
        ProjectNotification.read_at     == None,   # noqa: E711
        ProjectNotification.type.like("re_stakeholder_%"),
    ).order_by(ProjectNotification.created_at.desc()).limit(20).all()

    # Sidebar counts (same pattern as other project routes)
    counts = {}
    for level in ("business_target", "critical_capability", "business_process", "realization"):
        counts[level] = (
            db.query(ProjectNode)
            .filter(ProjectNode.project_id == project_id, ProjectNode.level == level)
            .count()
        )

    return request.app.state.templates.TemplateResponse(
        request, "nodes/my_realizations.html", {
            "request":          request,
            "current_user":     user,
            "project":          project,
            "data_context":     "re",
            "level":            "realization",
            "re_nodes":         re_enriched,
            "notifs":           notifs,
            "counts":           counts,
            "user_project_role": role,
            "unread_count":     get_unread_notification_count(db, uid),
        }
    )


def _flux_state(db, project_id: int) -> dict:
    """V75-9: the continuous-intake card of the project settings."""
    from packages.documents.services.flux_service import state
    return state(db, project_id)
