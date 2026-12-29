"""Signal arbitration routes — validate, reject, reformulate, defer, score-proposal, node-proposals."""
from core.timeutil import utcnow

from core.pipeline.score_service import generate_score_proposal
import logging, threading
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from sqlalchemy.orm import Session
from core.database import get_db
from core.models import (
    DocumentPassage, AnalysisRun, Signal,
    ProjectNode, DOMNode, DOMActivation,
    DecisionCase, SignalTension,   # WP4 — Decision Case integration
)
from core.auth import get_current_user, get_project_role, log_action

from api.routes.analysis_routes import _build_lineage_block
from core.api_helpers import get_api_key
from core.errors import internal_error_ref
logger = logging.getLogger(__name__)

router = APIRouter(prefix="/projects/{project_id}/documents", tags=["documents"])


# ── Signal arbitration routes (v0.14) ──────────────────────────────────────

def _review_url(project_id: int, sig, *, undated: bool = False) -> str:
    run_id = sig.analysis_run_id
    base = (f"/projects/{project_id}/documents/analysis/{run_id}/review" if run_id
            else f"/projects/{project_id}/documents")
    return base + (f"?undated={sig.id}" if undated else "") + f"#sig-{sig.id}"


_UNDATED_MSG = ("This signal has no usable date: neither the passage nor its document says when it "
                "applies, or the date given is not one (YYYY, YYYY-QN, YYYY-HN, YYYY-MM, YYYY-MM-DD). "
                "Date it (or set it aside) before validating.")


def _calibration_log(db, project_id: int, sig_ids, decision: str, user_id) -> None:
    """Record arbitrations made outside the single-signal routes in the calibration log (S3 of the
    semantic-engineer review): without them, precision and recall rest on a partial sample."""
    from packages.decisions.services.signal_calibration_service import log_decision
    for sid in sig_ids:
        try:
            log_decision(db, sid, project_id, decision, decided_by=user_id)
        except Exception as _cal_err:  # noqa: BLE001 — the log never blocks an arbitration
            logger.debug("calibration log (%s): %s", decision, _cal_err)


def _xhr(request: Request) -> bool:
    return request.headers.get("x-requested-with") == "XMLHttpRequest"


def _arbitration_answer(request: Request, db, project_id: int, sig, since, url: str):
    """An arbitration made without reloading the page gets what it changed (R3 of the analyst-journey review);
    a classic form post is redirected as before."""
    if _xhr(request):
        from api.routes.analyst_routes import consequence_json
        db.refresh(sig)
        return JSONResponse(consequence_json(request, db, project_id, sig, since))
    return RedirectResponse(url=url, status_code=303)


def _undated_response(request: Request, project_id: int, sig):
    if request.headers.get("x-requested-with") == "XMLHttpRequest":
        return JSONResponse({"ok": False, "error": _UNDATED_MSG, "undated": True}, status_code=400)
    return RedirectResponse(url=_review_url(project_id, sig, undated=True), status_code=303)


def _ensure_dated(db, sig, form, user) -> bool:
    """A signal without a date cannot be taken into account: it is validated only once dated —
    by its passage or its document, or by the dates the analyst gives in the review form (which
    also re-date a dated signal when they differ). False when it stays undated or a date typed in
    the form is not a date."""
    from core.temporal import is_dated
    from packages.documents.services.temporal_service import date_from_document, date_signal, read_validity
    date_from_document(db, sig)       # its document may have been dated since the analysis
    vf, vt = (form.get("valid_from") or "").strip(), (form.get("valid_to") or "").strip()
    if vf or vt:
        try:
            if read_validity(vf, vt) != (sig.valid_from, sig.valid_to):
                date_signal(db, sig, vf, vt, user=user)
        except ValueError:
            return False
    return is_dated(sig)


def _apply_node_assessment(db, sig, project_id: int, analyst: str, user, form) -> None:
    """Transcribe onto the BT / CC / BP node the assessment the validated signal carries (with the
    analyst's corrections from the review form, if any)."""
    if sig.created_node_type != "project_node" or not sig.created_node_id:
        return
    from packages.documents.services.node_assessment_service import (
        apply_signal_assessment, read_form_overrides,
    )
    try:
        node_id = int(sig.created_node_id)
    except (TypeError, ValueError):
        return
    node = db.query(ProjectNode).filter(ProjectNode.id == node_id, ProjectNode.project_id == project_id).first()
    res = apply_signal_assessment(db, sig=sig, node=node, analyst=analyst,
                                  user_id=getattr(user, "id", None), overrides=read_form_overrides(form))
    if res["applied"]:
        log_action(db, user, "updated",
                   f"Assessment of '{node.name}' from signal #{sig.id}: " + ", ".join(res["applied"]),
                   entity_type="project_node", entity_id=str(node.id), project_id=project_id)


# ── Bulk acceptance of the AI's proposals of a run (30 Nov 2026) ──────────────

def _bulk_guard(request: Request, db, project_id: int, run_id: int):
    """(user, run, error response). Writers only; the run must belong to the project."""
    from core.models import AnalysisRun, Project
    user = get_current_user(request, db)
    if not user:
        return None, None, RedirectResponse(url="/login", status_code=303)
    if get_project_role(db, user, project_id) not in ("admin", "analyst"):
        return None, None, RedirectResponse(url=f"/projects/{project_id}/documents/analysis/{run_id}/review",
                                            status_code=303)
    run = db.query(AnalysisRun).filter(AnalysisRun.id == run_id, AnalysisRun.project_id == project_id).first()
    if run is None or db.query(Project).filter(Project.id == project_id).first() is None:
        return None, None, RedirectResponse(url=f"/projects/{project_id}/documents", status_code=303)
    return user, run, None


@router.get("/analysis/{run_id}/bulk", response_class=HTMLResponse)
def bulk_review_page(request: Request, project_id: int, run_id: int, db: Session = Depends(get_db)):
    """All the signals of the corpus run still waiting for review, optionally narrowed; untick, confirm."""
    from core.models import Project
    from packages.documents.services import bulk_review_service as brs
    user, run, resp = _bulk_guard(request, db, project_id, run_id)
    if resp:
        return resp
    c = brs.criteria(request.query_params)
    found = brs.candidates(db, project_id, run_id, c)
    return request.app.state.templates.TemplateResponse(request, "documents/bulk_review.html", {
        "user": user, "current_user": user, "project": db.query(Project).get(project_id), "run": run,
        "c": c, "found": found, "REASONS": brs.REASONS, "DIMENSIONS": brs.DIMENSIONS,
        "done": request.query_params.get("done"), "skipped": request.query_params.get("skipped"),
    })


@router.post("/analysis/{run_id}/bulk-validate")
async def bulk_validate(request: Request, project_id: int, run_id: int, db: Session = Depends(get_db)):
    """Validate the ticked signals that still pass the criteria; each one goes through the same validation as a
    single one (without a PPSD level change), then one commit."""
    from urllib.parse import urlencode
    from packages.documents.services import bulk_review_service as brs
    user, run, resp = _bulk_guard(request, db, project_id, run_id)
    if resp:
        return resp
    form = await request.form()
    c = brs.criteria(form)
    if form.get("confirm") != "1":
        q = urlencode({"criteria": "1", "min_conf": c["min_conf"], "min_docs": c["min_docs"], "dims": c["dims"],
                       **({"structural": "1"} if c["structural"] else {}),
                       **({"strong": "1"} if c["strong"] else {})}, doseq=True)
        return RedirectResponse(url=f"/projects/{project_id}/documents/analysis/{run_id}/bulk?{q}", status_code=303)
    keep, dropped = brs.selection(db, project_id, run_id, form.getlist("sig_ids"), c)
    people, validated_ids = [], []
    done = 0
    for sig in keep:
        if not _ensure_dated(db, sig, {}, user):
            dropped["undated"] += 1
            continue
        try:
            with db.begin_nested():
                if _validate_core(db, sig, project_id, user, {}, action="validated_bulk"):
                    people.append(sig.id)
            done += 1
            validated_ids.append(sig.id)
        except Exception as exc:                       # one bad signal never blocks the others
            logger.warning("bulk validation: signal #%s skipped: %s", sig.id, exc)
            dropped["error"] += 1
    log_action(db, user, "updated",
               f"Bulk acceptance of {done} AI signal proposal(s) from run #{run_id} "
               f"(confidence ≥ {c['min_conf']}, dimensions {', '.join(c['dims'])}, "
               f"structural {'included' if c['structural'] else 'excluded'}, "
               f"strong {'included' if c['strong'] else 'excluded'}, seen in ≥ {c['min_docs']} document(s))",
               entity_type="analysis_run", entity_id=str(run_id), project_id=project_id)
    db.commit()
    _calibration_log(db, project_id, validated_ids, "validated", user.id)
    if people:
        from packages.documents.services.stakeholder_service import extract_stakeholders_in_background
        key = get_api_key(db)
        for sid in people:
            extract_stakeholders_in_background(sid, key)
    q = urlencode({"done": done, "skipped": sum(dropped.values())})
    return RedirectResponse(url=f"/projects/{project_id}/documents/analysis/{run_id}/review?{q}", status_code=303)


def _activate_dc(db, sig, project_id: int, user) -> None:
    """Structural action: activate the DC a signal proposes."""
    dom_node = db.query(DOMNode).filter(DOMNode.id == (sig.dc_anchor_id or sig.existing_node_id)).first()
    if dom_node:
        existing_act = db.query(DOMActivation).filter(
            DOMActivation.project_id == project_id,
            DOMActivation.dom_node_id == dom_node.id,
        ).first()
        if existing_act:
            existing_act.active = True
            created_id = str(existing_act.id)
        else:
            act = DOMActivation(
                project_id=project_id,
                dom_node_id=dom_node.id,
                active=True,
                driver="opportunity",
            )
            db.add(act)
            db.flush()
            created_id = str(act.id)
        sig.created_node_id = created_id
        sig.created_node_type = "dom_activation"
        log_action(db, user, "created",
                   f"Activated DC '{dom_node.label_en}' from signal #{sig.id}",
                   entity_type="dom_activation", entity_id=created_id, project_id=project_id)


def _create_node(db, sig, project_id: int, user, analyst: str, doc_title: str) -> None:
    """Structural action: create the BT / CC / BP / RE node a signal proposes, with its lineage."""
    level_map = {"BT": "business_target", "CC": "critical_capability",
                 "BP": "business_process", "RE": "realization"}
    level = level_map.get(sig.target_level, sig.target_level.lower())
    name = (sig.final_name or sig.proposed_name or "").strip()
    desc = (sig.final_desc or sig.proposed_desc or "").strip()
    lineage = _build_lineage_block(sig, analyst, doc_title, desc)
    full_desc = desc + lineage
    parent_id = None
    if sig.parent_node_id:
        try:
            parent_id = int(sig.parent_node_id)
        except (ValueError, TypeError):
            pass
    new_node = ProjectNode(
        project_id=project_id,
        level=level,
        name=name,
        description=full_desc,
        parent_id=parent_id,
        status="draft",
    )
    db.add(new_node)
    db.flush()
    sig.created_node_id = str(new_node.id)
    sig.created_node_type = "project_node"
    log_action(db, user, "created",
               f"Created {sig.target_level} node '{name}' from signal #{sig.id}",
               entity_type="project_node", entity_id=str(new_node.id), project_id=project_id)


def _enrich_node(db, sig, project_id: int, user, analyst: str, doc_title: str) -> None:
    """Structural action: add a signal's contribution, with its lineage, to an existing node."""
    # Safely parse existing_node_id — legacy DB rows may contain 'sig_X' strings
    # (generated by corpus_service before v0.15.1 fix). Strip any non-numeric prefix.
    raw_id = (sig.existing_node_id or "").strip()
    if raw_id.startswith("sig_"):
        raw_id = raw_id[4:]  # strip legacy "sig_" prefix
    try:
        existing_id = int(raw_id)
    except (ValueError, TypeError):
        existing_id = None

    if existing_id:
        node = db.query(ProjectNode).filter(
            ProjectNode.id == existing_id,
            ProjectNode.project_id == project_id,
        ).first()
        if node:
            contribution = (sig.final_desc or sig.proposed_desc or "").strip()
            lineage = _build_lineage_block(sig, analyst, doc_title, contribution)
            node.description = (node.description or "") + lineage
            sig.created_node_id = str(existing_id)
            sig.created_node_type = "project_node"
            log_action(db, user, "updated",
                       f"Enriched node '{node.name}' from signal #{sig.id}",
                       entity_type="project_node", entity_id=str(existing_id), project_id=project_id)
    else:
        # existing_node_id was a cross-signal reference (prior signal pseudo-node),
        # not a real ProjectNode — treat as a pure signal, no structural action.
        logger.warning(
            f"validate_signal #{sig.id}: existing_node_id '{sig.existing_node_id}' "
            f"is not a valid ProjectNode id — skipping enrich action"
        )


def _structural_action(db, sig, project_id: int, user, analyst: str) -> None:
    doc_title = "Unknown document"
    if sig.source_passage_id:
        passage = db.query(DocumentPassage).filter(DocumentPassage.id == sig.source_passage_id).first()
        if passage and passage.document:
            doc_title = passage.document.title or passage.document.filename
    if sig.action_type == "create" and sig.target_level == "DC":
        _activate_dc(db, sig, project_id, user)
    elif sig.action_type == "create" and sig.target_level in ("BT", "CC", "BP", "RE"):
        _create_node(db, sig, project_id, user, analyst, doc_title)
    elif sig.action_type == "enrich" and sig.existing_node_type == "project_node":
        _enrich_node(db, sig, project_id, user, analyst, doc_title)


def _strong_signal_update(db, sig, project_id: int, user, analyst: str, ppsd_update_mode: str, ppsd_level, ppsd_note) -> None:
    # v0.39 — Strong signal: apply PPSD state update if analyst chose 'now'
    if ppsd_update_mode == "now" and sig.is_strong and sig.dc_anchor_id and ppsd_level:
        sig_id = sig.id
        try:
            from packages.documents.services.strong_signal_service import apply_strong_signal
            with db.begin_nested():        # a failed level update never takes the validation down with it
                apply_strong_signal(
                    db,
                    signal       = sig,
                    project_id   = project_id,
                    dc_anchor_id = sig.dc_anchor_id,
                    ppsd_level   = ppsd_level,
                    analyst_note = ppsd_note,
                    user_id      = user.id,
                    username     = analyst,
                )
        except Exception as _e:
            logger.warning("validate_signal: strong signal PPSD update failed for #%d: %s", sig_id, _e)
    elif ppsd_update_mode == "now" and sig.is_strong and ppsd_level and not sig.dc_anchor_id:
        _strong_signal_on_natives(db, sig, project_id, user, analyst, ppsd_level, ppsd_note)
    elif ppsd_update_mode == "defer" and sig.is_strong:
        # Mark as planned — no DCStateIndicator write, reminder surfaces in My Workspace
        if sig.temporality not in ("planned",):
            sig.temporality = "planned"


def _strong_signal_on_natives(db, sig, project_id: int, user, analyst: str, ppsd_level, ppsd_note) -> None:
    """A strong signal attached to native DCs moves the current level of each native (V75-2, open point 3)."""
    from packages.dc_dashboard.services.state_service import set_ppsd_level
    from packages.documents.services.signal_targets_service import native_ids
    for nid in native_ids(db, sig):
        try:
            with db.begin_nested():
                set_ppsd_level(db, project_id=project_id, dc_anchor_id=None, native_id=nid,
                               ppsd_sub=sig.ppsd_dimension, which="current", level=ppsd_level, note=ppsd_note,
                               signal_ids=[sig.id], changed_by=analyst, user_id=user.id)
        except Exception as _e:      # never takes the validation down with it, as for anchors
            logger.warning("validate_signal: native level update failed for #%d / native %s: %s", sig.id, nid, _e)


def _drift_check(db, sig, project_id: int, user) -> None:
    # ── Improvement 7 — Auto drift detection ──────────────────────────────
    # When a degradation signal is validated on a DC that has an active
    # decision case in 'executing' or 'monitoring', automatically check
    # whether the new signal represents a drift against the active projection.
    if sig.direction == "degradation" and sig.dc_anchor_id:
        try:
            _trigger_drift_check_on_signal(db, sig, project_id, user.id)
        except Exception as _drift_err:
            # Non-blocking — drift detection failure must never abort the validation
            logger.warning(
                "Drift check skipped for signal #%d on dc=%s: %s",
                sig.id, sig.dc_anchor_id, _drift_err,
            )


def _validate_core(db, sig, project_id: int, user, form, *, ppsd_update_mode: str = "skip",
                   ppsd_level=None, ppsd_note=None, action: str = "validated") -> bool:
    """Everything a validation does except the commit and what follows it: structural action (create /
    enrich a node, activate a DC), assessment transcription, status, supersession or tension detection,
    strong-signal PPSD update, drift check. Shared by the single and the bulk validation.
    Returns True when a People signal calls for the stakeholder extraction after the commit."""
    now = utcnow()
    analyst = user.display_name or user.username

    _structural_action(db, sig, project_id, user, analyst)

    # Assessment of a BT / CC / BP stated in the document: levels, why, who carries it
    _apply_node_assessment(db, sig, project_id, analyst, user, form)

    sig.status = "validated"
    sig.reviewed_by = analyst
    sig.reviewed_at = now
    sig.applied_at = now
    sig.applied_by = analyst
    sig.application_action = action
    # A newer version of its document already replaces it: superseded as of that version's date
    from packages.documents.services.document_version_service import apply_to_validated_signal
    if not apply_to_validated_signal(db, sig, user):
        # GAP-05 — trigger tension detection after validation
        from packages.documents.services.tension_service import detect_tensions_for_signal
        detect_tensions_for_signal(db, signal=sig, project_id=project_id)
    # GAP-07 — stakeholder extraction for people-dimension signals: an LLM call, started after
    # the commit below in a background thread so that it never holds the request
    _extract_stakeholders = sig.ppsd_dimension == "people"

    _strong_signal_update(db, sig, project_id, user, analyst, ppsd_update_mode, ppsd_level, ppsd_note)
    _drift_check(db, sig, project_id, user)

    return _extract_stakeholders


@router.post("/signals/{sig_id}/validate")
async def validate_signal(
    request: Request,
    project_id: int,
    sig_id: int,
    db: Session = Depends(get_db),
):
    """Validate a signal: apply structural action if present (create/enrich node).

    v0.39 — strong signal branch:
    Optional form fields (only sent by the strong signal UI block):
      ppsd_update_mode : 'now' | 'defer' | 'skip'  (default: skip → classic behaviour)
      ppsd_level       : leading | on_par | basic | absent  (required when mode='now'):
                         the level observed today; the commitment status is recomputed
      ppsd_note        : free text (optional)
    """
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)

    sig = db.query(Signal).filter(
        Signal.id == sig_id, Signal.project_id == project_id
    ).first()
    if not sig or sig.status not in ("proposed", "deferred"):
        return RedirectResponse(url=f"/projects/{project_id}/documents", status_code=303)

    # v0.39 — read strong signal form params (present only when UI sends them)
    form = await request.form()
    if not _ensure_dated(db, sig, form, user):
        return _undated_response(request, project_id, sig)
    ppsd_update_mode = (form.get("ppsd_update_mode") or "skip").strip()
    ppsd_level       = (form.get("ppsd_level") or "").strip() or None
    ppsd_note        = (form.get("ppsd_note") or "").strip() or None

    run_id = sig.analysis_run_id
    since = utcnow()
    _extract_stakeholders = _validate_core(db, sig, project_id, user, form, ppsd_update_mode=ppsd_update_mode,
                                           ppsd_level=ppsd_level, ppsd_note=ppsd_note)

    db.commit()
    if _extract_stakeholders:
        from packages.documents.services.stakeholder_service import extract_stakeholders_in_background
        extract_stakeholders_in_background(sig.id, get_api_key(db))

    # R-CAL-2: log analyst decision for calibration feedback loop
    try:
        from packages.decisions.services.signal_calibration_service import log_decision
        log_decision(db, sig_id, project_id, "validated", decided_by=user.id)
    except Exception as _cal_err:
        logger.debug("calibration log (validated): %s", _cal_err)

    return _arbitration_answer(request, db, project_id, sig, since,
                               f"/projects/{project_id}/documents/analysis/{run_id}/review#sig-{sig_id}")




# ── Improvement 7 — Drift auto-detection helper ───────────────────────────────

def _trigger_drift_check_on_signal(db, signal, project_id: int, user_id: int) -> None:
    """
    Called after a degradation signal is validated.

    Checks whether any DecisionCase in 'executing' or 'monitoring' on the
    same DC has an active ConsequenceProjection. If so, runs check_drift()
    and records the result as a DriftEvent with auto_detected=True.

    Non-blocking: all errors are logged and swallowed by caller.
    """
    from core.models import DecisionCase, ConsequenceProjection

    active_cases = (
        db.query(DecisionCase)
        .filter(
            DecisionCase.project_id == project_id,
            DecisionCase.status.in_(["executing", "monitoring"]),
        )
        .all()
    )
    if not active_cases:
        return

    # Filter to cases whose primary DC matches the signal DC
    relevant_cases = [
        c for c in active_cases
        if (c.signal and c.signal.dc_anchor_id == signal.dc_anchor_id)
        or (c.tension and c.tension.dc_anchor_id == signal.dc_anchor_id)
    ]
    if not relevant_cases:
        return

    try:
        from packages.decisions.services.consequence_service import check_drift
    except ImportError:
        return

    for case in relevant_cases:
        # Check if a projection exists for this case
        projection = (
            db.query(ConsequenceProjection)
            .filter(ConsequenceProjection.case_id == case.id, ConsequenceProjection.is_active.is_(True))
            .order_by(ConsequenceProjection.id.desc())
            .first()
        )
        if not projection:
            continue

        try:
            drift_events = check_drift(db, projection.id, user_id, {})
            if drift_events:
                # Mark as auto-detected
                for ev in drift_events:
                    if hasattr(ev, "auto_detected"):
                        ev.auto_detected = True
                db.flush()
                logger.info(
                    "Auto drift check: signal #%d → case #%d → %d drift event(s)",
                    signal.id, case.id, len(drift_events),
                )
        except Exception as exc:
            logger.debug(
                "Drift check failed for case #%d from signal #%d: %s",
                case.id, signal.id, exc,
            )

# ── v0.39 — Strong signal: PPSD suggestion endpoint ─────────────────────────────

@router.get("/signals/{sig_id}/ppsd-suggestion")
def get_ppsd_suggestion(
    request: Request,
    project_id: int,
    sig_id: int,
    db: Session = Depends(get_db),
):
    """
    Return AI-suggested PPSD level for a strong signal.

    Called by the detail pane JS when the analyst clicks a strong signal row.
    Also returns the current DCStateIndicator level for that dimension so the
    UI can show the delta.

    Response:
      { ok, is_strong, ppsd_sub, suggested_level, current_level, target_level, status, rationale, temporality }
    """
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    sig = db.query(Signal).filter(
        Signal.id == sig_id, Signal.project_id == project_id
    ).first()
    if not sig:
        return JSONResponse({"error": "Signal not found"}, status_code=404)

    is_strong = sig.is_strong

    if not is_strong:
        return JSONResponse({
            "ok":             True,
            "is_strong":      False,
            "ppsd_sub":       sig.ppsd_dimension,
            "suggested_level": None,
            "current_level":   None,
            "target_level":    None,
            "status":          None,
            "rationale":      None,
            "temporality":    sig.temporality,
        })

    from packages.documents.services.strong_signal_service import suggest_ppsd_update
    suggestion = suggest_ppsd_update(sig)

    # Fetch current DCStateIndicator for this dimension
    current_level = None
    target_level = None
    status = "unknown"
    if sig.dc_anchor_id:
        from core.models import DCStateIndicator
        ind = db.query(DCStateIndicator).filter(
            DCStateIndicator.project_id   == project_id,
            DCStateIndicator.dc_anchor_id == sig.dc_anchor_id,
            DCStateIndicator.dimension    == "ppsd",
            DCStateIndicator.ppsd_sub     == sig.ppsd_dimension,
        ).first()
        if ind:
            current_level = ind.current_level
            target_level = ind.commitment_level
            status = ind.current_value

    return JSONResponse({
        "ok":              True,
        "is_strong":       True,
        "ppsd_sub":        suggestion["ppsd_sub"],
        "suggested_level": suggestion["suggested_level"],
        "current_level":   current_level,
        "target_level":    target_level,
        "status":          status,
        "rationale":       suggestion["rationale"],
        "temporality":     suggestion["temporality"],
    })


# ── Times of a signal (m099): dating, setting an undated signal aside, expired promises ──

def _back(request: Request, fallback: str) -> str:
    """Return to the page the form was posted from (review page or TIF dashboard)."""
    ref = request.headers.get("referer") or ""
    from urllib.parse import urlparse
    u = urlparse(ref)
    if u.path.startswith("/projects/") and (not u.netloc or u.netloc == request.url.netloc):
        return u.path + (f"?{u.query}" if u.query else "")
    return fallback


@router.post("/signals/{sig_id}/validity")
async def set_signal_validity(request: Request, project_id: int, sig_id: int, db: Session = Depends(get_db)):
    """Date (or re-date) a signal: valid_from / valid_to, at any precision."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    sig = db.query(Signal).filter(Signal.id == sig_id, Signal.project_id == project_id).first()
    if not sig or sig.status in ("rejected", "set_aside"):
        return JSONResponse({"ok": False, "error": "Signal not found"}, status_code=404)
    form = await request.form()
    from packages.documents.services.temporal_service import date_signal
    try:
        date_signal(db, sig, form.get("valid_from"), form.get("valid_to"), user=user,
                    reason=(form.get("reason") or "").strip() or None)
    except ValueError as e:
        if "application/json" in (request.headers.get("accept") or ""):
            return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
        return RedirectResponse(url=_back(request, _review_url(project_id, sig, undated=True)), status_code=303)
    from core.temporal import label
    log_action(db, user, "updated", f"Signal #{sig.id} dated {label(sig.valid_from, sig.valid_to)}",
               entity_type="signal", entity_id=str(sig.id), project_id=project_id)
    db.commit()
    if "application/json" in (request.headers.get("accept") or ""):
        return JSONResponse({"ok": True, "valid_from": sig.valid_from, "valid_to": sig.valid_to,
                             "label": label(sig.valid_from, sig.valid_to)})
    return RedirectResponse(url=_back(request, _review_url(project_id, sig)), status_code=303)


@router.get("/signals/{sig_id}/set-aside-impact")
def signal_set_aside_impact(request: Request, project_id: int, sig_id: int, db: Session = Depends(get_db)):
    """What rests on an undated signal — shown before the analyst sets it aside for good."""
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)
    sig = db.query(Signal).filter(Signal.id == sig_id, Signal.project_id == project_id).first()
    if not sig:
        return JSONResponse({"error": "Signal not found"}, status_code=404)
    from packages.documents.services.temporal_service import set_aside_impact
    return JSONResponse(set_aside_impact(db, sig))


@router.post("/signals/{sig_id}/set-aside")
async def set_signal_aside(request: Request, project_id: int, sig_id: int, db: Session = Depends(get_db)):
    """Set an undated signal aside for good. Requires a reason and the explicit acknowledgement
    that what rested on it was reviewed (the impact dialog sends acknowledged=1)."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    sig = db.query(Signal).filter(Signal.id == sig_id, Signal.project_id == project_id).first()
    if not sig or sig.status in ("rejected", "set_aside"):
        return JSONResponse({"ok": False, "error": "Signal not found"}, status_code=404)
    form = await request.form()
    if form.get("acknowledged") != "1":
        return JSONResponse({"ok": False, "error": "Review what depends on the signal first."}, status_code=400)
    from packages.documents.services.temporal_service import set_aside
    try:
        impact = set_aside(db, sig, reason=form.get("reason") or "", user=user)
    except ValueError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
    log_action(db, user, "updated",
               f"Signal #{sig.id} set aside (undated): {sig.set_aside_reason} — "
               f"{len(impact['cases'])} case(s), {len(impact['causal_nodes'])} causal node(s), "
               f"{len(impact['tensions'])} tension(s) concerned",
               entity_type="signal", entity_id=str(sig.id), project_id=project_id)
    db.commit()
    _calibration_log(db, project_id, [sig.id], "deferred", user.id)
    if "application/json" in (request.headers.get("accept") or ""):
        return JSONResponse({"ok": True, "impact": impact})
    return RedirectResponse(url=_back(request, _review_url(project_id, sig)), status_code=303)


@router.post("/signals/{sig_id}/promise-no-effect")
async def confirm_promise_no_effect(request: Request, project_id: int, sig_id: int, db: Session = Depends(get_db)):
    """Confirm that an expired promise had no effect: it leaves the analysis."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    sig = db.query(Signal).filter(Signal.id == sig_id, Signal.project_id == project_id).first()
    if not sig:
        return JSONResponse({"ok": False, "error": "Signal not found"}, status_code=404)
    form = await request.form()
    from packages.documents.services.temporal_service import confirm_no_effect
    try:
        confirm_no_effect(db, sig, user=user, note=form.get("note"))
    except ValueError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
    log_action(db, user, "updated", f"Expired promise #{sig.id} confirmed without effect",
               entity_type="signal", entity_id=str(sig.id), project_id=project_id)
    db.commit()
    return RedirectResponse(url=_back(request, f"/projects/{project_id}/tif"), status_code=303)


@router.post("/signals/{sig_id}/reject")
async def reject_signal(
    request: Request,
    project_id: int,
    sig_id: int,
    db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)

    sig = db.query(Signal).filter(
        Signal.id == sig_id, Signal.project_id == project_id
    ).first()
    if not sig or sig.status in ("validated", "reformulated", "rejected"):
        run_id = sig.analysis_run_id if sig else None
        dest = f"/projects/{project_id}/documents/analysis/{run_id}/review" if run_id else f"/projects/{project_id}/documents"
        return RedirectResponse(url=dest, status_code=303)

    # R-CAL-2: capture rejection reason from form (optional)
    form = await request.form()
    rejection_reason = (form.get("rejection_reason") or "").strip() or None

    run_id = sig.analysis_run_id
    since = utcnow()
    sig.status = "rejected"
    sig.reviewed_by = user.display_name or user.username
    sig.reviewed_at = utcnow()
    sig.application_action = "rejected"
    # Bug 3 fix: supersede tensions created by this signal before rejection
    from packages.documents.services.tension_service import supersede_tensions_for_signal
    supersede_tensions_for_signal(db, signal_id=sig_id)
    db.commit()

    # R-CAL-2: log analyst decision for calibration feedback loop
    try:
        from packages.decisions.services.signal_calibration_service import log_decision
        log_decision(db, sig_id, project_id, "rejected",
                     decided_by=user.id, rejection_reason=rejection_reason)
    except Exception as _cal_err:
        logger.debug("calibration log (rejected): %s", _cal_err)

    return _arbitration_answer(request, db, project_id, sig, since,
                               f"/projects/{project_id}/documents/analysis/{run_id}/review#sig-{sig_id}")


@router.post("/signals/{sig_id}/convert-to-dc-signal")
async def convert_dc_proposal(request: Request, project_id: int, sig_id: int, db: Session = Depends(get_db)):
    """A proposed "new DC" that is not a capability (a risk, a role…) becomes a signal on an existing DC anchor."""
    from packages.documents.services.signal_service import convert_dc_proposal_to_anchor
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    sig = db.query(Signal).filter(Signal.id == sig_id, Signal.project_id == project_id).first()
    if sig is None:
        return RedirectResponse(url=f"/projects/{project_id}/documents", status_code=303)
    back = f"/projects/{project_id}/documents/analysis/{sig.analysis_run_id}/review#sig-{sig_id}"
    from core.auth import can_align
    if not can_align(db, user, project_id):
        return RedirectResponse(url=back, status_code=303)
    form = await request.form()
    error = convert_dc_proposal_to_anchor(
        db, sig, form.get("dc_anchor_id", ""), (form.get("ppsd_dimension") or "").strip(),
        note=form.get("analyst_note", ""), analyst=user.display_name or user.username)
    if error:
        db.rollback()
        return JSONResponse({"error": error}, status_code=400)
    log_action(db, user, "updated", f"Signal #{sig.id}: DC proposal converted to a signal on {sig.dc_anchor_id}",
               entity_type="signal", entity_id=str(sig.id), project_id=project_id)
    db.commit()
    return RedirectResponse(url=back, status_code=303)


@router.post("/signals/{sig_id}/convert-to-native")
async def convert_dc_proposal_native(request: Request, project_id: int, sig_id: int, db: Session = Depends(get_db)):
    """A proposed "new DC" that the organisation runs as its own capability becomes a native DC, mapped to the
    anchors chosen (with the components covered on each), and the signal is attached to it (V75-2)."""
    from packages.documents.services.signal_targets_service import convert_dc_proposal_to_native
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    sig = db.query(Signal).filter(Signal.id == sig_id, Signal.project_id == project_id).first()
    if sig is None:
        return RedirectResponse(url=f"/projects/{project_id}/documents", status_code=303)
    back = f"/projects/{project_id}/documents/analysis/{sig.analysis_run_id}/review#sig-{sig_id}"
    from core.auth import can_align
    if not can_align(db, user, project_id):
        return RedirectResponse(url=back, status_code=303)
    form = await request.form()
    anchors = [(form.get(f"anchor_{i}"), form.getlist(f"covers_{i}")) for i in (1, 2, 3) if form.get(f"anchor_{i}")]
    raw_native, raw_ou = str(form.get("native_id") or ""), str(form.get("owner_ou_id") or "")
    error = convert_dc_proposal_to_native(
        db, sig, native_id=int(raw_native) if raw_native.isdigit() else None, name=(form.get("name") or "").strip(),
        anchors=anchors, dimension=(form.get("ppsd_dimension") or "").strip(),
        owner_ou_id=int(raw_ou) if raw_ou.isdigit() else None, perimeter=form.get("perimeter") or "",
        note=form.get("analyst_note", ""), analyst=user.display_name or user.username, user_id=user.id)
    if error:
        db.rollback()
        return JSONResponse({"error": error}, status_code=400)
    log_action(db, user, "updated", f"Signal #{sig.id}: DC proposal attached to a native capability",
               entity_type="signal", entity_id=str(sig.id), project_id=project_id)
    db.commit()
    return RedirectResponse(url=back, status_code=303)


@router.post("/signals/{sig_id}/re-anchor")
async def re_anchor_signal(request: Request, project_id: int, sig_id: int, db: Session = Depends(get_db)):
    """Put a signal on the right DC anchor(s) or native(s) without arbitrating it — alignment work open to
    semantic engineers as to analysts (S1 of the semantic-engineer review). Form: ``anchor_ids`` or
    ``native_ids`` (repeated), optional ``back`` (a page of this project)."""
    from core.auth import can_align
    from packages.documents.services.signal_targets_service import re_anchor
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    sig = db.query(Signal).filter(Signal.id == sig_id, Signal.project_id == project_id).first()
    if sig is None:
        return JSONResponse({"ok": False, "error": "Signal not found"}, status_code=404)
    if not can_align(db, user, project_id):
        return JSONResponse({"ok": False, "error": "Insufficient role for this action"}, status_code=403)
    form = await request.form()
    back = str(form.get("back") or "")
    if not back.startswith(f"/projects/{project_id}/"):
        back = f"/projects/{project_id}/vocabulary-work"
    since = utcnow()
    error = re_anchor(db, sig, anchor_ids=[str(a) for a in form.getlist("anchor_ids") if a],
                      native_ids_=[str(n) for n in form.getlist("native_ids") if n])
    if error:
        db.rollback()
        return JSONResponse({"ok": False, "error": error}, status_code=400)
    log_action(db, user, "updated", f"Signal #{sig.id} re-anchored ({sig.dc_anchor_id or 'native'})",
               entity_type="signal", entity_id=str(sig.id), project_id=project_id)
    db.commit()
    return _arbitration_answer(request, db, project_id, sig, since, back)


@router.post("/signals/{sig_id}/anchor-check/keep")
async def keep_checked_anchor(request: Request, project_id: int, sig_id: int, db: Session = Depends(get_db)):
    """Close an "anchor to check" / "DC to identify" flag: the analyst keeps the signal's anchor (V75-4, R4)."""
    from core.auth import can_align
    from packages.documents.services.anchor_check_service import resolve
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)
    sig = db.query(Signal).filter(Signal.id == sig_id, Signal.project_id == project_id).first()
    if sig is None:
        return JSONResponse({"ok": False, "error": "Signal not found"}, status_code=404)
    if not can_align(db, user, project_id):
        return JSONResponse({"ok": False, "error": "Insufficient role for this action"}, status_code=403)
    form = await request.form()
    back = str(form.get("back") or "")
    if not back.startswith(f"/projects/{project_id}/"):
        back = f"/projects/{project_id}/documents/analysis/{sig.analysis_run_id}/review"
    if resolve(db, sig.id, "kept", user.id):
        log_action(db, user, "updated", f"Signal #{sig.id}: anchor {sig.dc_anchor_id} kept after the anchor check",
                   entity_type="signal", entity_id=str(sig.id), project_id=project_id)
    db.commit()
    if _xhr(request):
        return JSONResponse({"ok": True, "signal_id": sig.id})
    return RedirectResponse(url=f"{back}#sig-{sig.id}", status_code=303)


@router.post("/signals/{sig_id}/reformulate")
async def reformulate_signal(
    request: Request,
    project_id: int,
    sig_id: int,
    db: Session = Depends(get_db),
):
    """Reformulate (annotate) a signal then validate it immediately.
    Cannot redirect to POST /validate — HTTP 303 would issue a GET.
    Instead we apply the analyst edits and run the validate logic inline.
    """
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)

    sig = db.query(Signal).filter(
        Signal.id == sig_id, Signal.project_id == project_id
    ).first()
    if not sig or sig.status != "proposed":
        return RedirectResponse(url=f"/projects/{project_id}/documents", status_code=303)

    # 1. Apply analyst corrections
    form = await request.form()
    if not _ensure_dated(db, sig, form, user):
        return _undated_response(request, project_id, sig)
    sig.final_name = form.get("final_name", "").strip() or None
    sig.final_desc = form.get("final_desc", "").strip() or None

    # TIF: record revision if direction or dimension changed (analytical_reinterpretation)
    new_intensity = form.get("intensity", "").strip() or None
    new_note = form.get("analyst_note", "").strip() or None
    _tif_fields = {
        "intensity":       (sig.intensity,       new_intensity),
        "ppsd_dimension":  (sig.ppsd_dimension,  form.get("ppsd_dimension", "").strip() or None),
        "direction":       (sig.direction,        form.get("direction", "").strip() or None),
        "dc_anchor_id":    (sig.dc_anchor_id,     form.get("dc_anchor_id", "").strip() or None),
    }
    for _field, (_old, _new) in _tif_fields.items():
        if _new and _old and _new != _old:
            try:
                from packages.tif.services.tif_service import record_signal_revision
                record_signal_revision(
                    db,
                    signal_id      = sig.id,
                    project_id     = project_id,
                    revised_by     = user.id if user else None,
                    revision_type  = "analytical_reinterpretation",
                    field_changed  = _field,
                    old_value      = _old,
                    new_value      = _new,
                    revision_reason= "Reformulated by analyst",
                )
            except Exception as _e:
                logger.warning("TIF revision hook failed: %s", _e)

    sig.intensity = new_intensity
    sig.analyst_note = new_note
    # Apply field corrections from form if provided
    for _field, (_, _new) in _tif_fields.items():
        if _new and _field != "intensity":
            setattr(sig, _field, _new)

    # flush without commit so validate logic sees the updated fields
    db.flush()

    # 2. Run validate logic inline (same as validate_signal)
    run_id = sig.analysis_run_id
    now = utcnow()
    analyst = user.display_name or user.username

    doc_title = "Unknown document"
    if sig.source_passage_id:
        passage = db.query(DocumentPassage).filter(DocumentPassage.id == sig.source_passage_id).first()
        if passage and passage.document:
            doc_title = passage.document.title or passage.document.filename

    if sig.action_type == "create" and sig.target_level == "DC":
        dom_node = db.query(DOMNode).filter(DOMNode.id == (sig.dc_anchor_id or sig.existing_node_id)).first()
        if dom_node:
            existing_act = db.query(DOMActivation).filter(
                DOMActivation.project_id == project_id,
                DOMActivation.dom_node_id == dom_node.id,
            ).first()
            if existing_act:
                existing_act.active = True
                created_id = str(existing_act.id)
            else:
                act = DOMActivation(
                    project_id=project_id,
                    dom_node_id=dom_node.id,
                    active=True,
                    driver="opportunity",
                )
                db.add(act)
                db.flush()
                created_id = str(act.id)
            sig.created_node_id = created_id
            sig.created_node_type = "dom_activation"
            log_action(db, user, "created",
                       f"Activated DC '{dom_node.label_en}' from signal #{sig_id} (reformulated)",
                       entity_type="dom_activation", entity_id=created_id, project_id=project_id)

    elif sig.action_type == "create" and sig.target_level in ("BT", "CC", "BP", "RE"):
        level_map = {"BT": "business_target", "CC": "critical_capability",
                     "BP": "business_process", "RE": "realization"}
        level = level_map.get(sig.target_level, sig.target_level.lower())
        name = (sig.final_name or sig.proposed_name or "").strip()
        desc = (sig.final_desc or sig.proposed_desc or "").strip()
        lineage = _build_lineage_block(sig, analyst, doc_title, desc)
        full_desc = desc + lineage
        parent_id = None
        if sig.parent_node_id:
            try:
                parent_id = int(sig.parent_node_id)
            except (ValueError, TypeError):
                pass
        new_node = ProjectNode(
            project_id=project_id,
            level=level,
            name=name,
            description=full_desc,
            parent_id=parent_id,
            status="draft",
        )
        db.add(new_node)
        db.flush()
        sig.created_node_id = str(new_node.id)
        sig.created_node_type = "project_node"
        log_action(db, user, "created",
                   f"Created {sig.target_level} node '{name}' from signal #{sig_id} (reformulated)",
                   entity_type="project_node", entity_id=str(new_node.id), project_id=project_id)

    elif sig.action_type == "enrich" and sig.existing_node_type == "project_node":
        # Safely parse existing_node_id — legacy DB rows may contain 'sig_X' strings
        raw_id = (sig.existing_node_id or "").strip()
        if raw_id.startswith("sig_"):
            raw_id = raw_id[4:]
        try:
            existing_id = int(raw_id)
        except (ValueError, TypeError):
            existing_id = None
        if existing_id:
            node = db.query(ProjectNode).filter(
                ProjectNode.id == existing_id,
                ProjectNode.project_id == project_id,
            ).first()
            if node:
                contribution = (sig.final_desc or sig.proposed_desc or "").strip()
                lineage = _build_lineage_block(sig, analyst, doc_title, contribution)
                node.description = (node.description or "") + lineage
                sig.created_node_id = str(existing_id)
                sig.created_node_type = "project_node"
                log_action(db, user, "updated",
                           f"Enriched node '{node.name}' from signal #{sig_id} (reformulated)",
                           entity_type="project_node", entity_id=str(existing_id), project_id=project_id)

    # Assessment of a BT / CC / BP stated in the document: levels, why, who carries it
    _apply_node_assessment(db, sig, project_id, analyst, user, form)

    sig.status = "validated"
    sig.reviewed_by = analyst
    sig.reviewed_at = now
    sig.applied_at = now
    sig.applied_by = analyst
    sig.application_action = "reformulated"
    # A newer version of its document already replaces it: superseded as of that version's date
    from packages.documents.services.document_version_service import apply_to_validated_signal
    if not apply_to_validated_signal(db, sig, user):
        # GAP-05 — trigger tension detection after validation
        from packages.documents.services.tension_service import detect_tensions_for_signal
        detect_tensions_for_signal(db, signal=sig, project_id=project_id)
    # GAP-07 — stakeholder extraction for people-dimension signals: an LLM call, started after
    # the commit below in a background thread so that it never holds the request
    _extract_stakeholders = sig.ppsd_dimension == "people"
    db.commit()
    if _extract_stakeholders:
        from packages.documents.services.stakeholder_service import extract_stakeholders_in_background
        extract_stakeholders_in_background(sig.id, get_api_key(db))

    # R-CAL-2: log analyst decision for calibration feedback loop
    try:
        from packages.decisions.services.signal_calibration_service import log_decision
        log_decision(db, sig_id, project_id, "reformulated", decided_by=user.id)
    except Exception as _cal_err:
        logger.debug("calibration log (reformulated): %s", _cal_err)

    return RedirectResponse(
        url=f"/projects/{project_id}/documents/analysis/{run_id}/review#sig-{sig_id}",
        status_code=303,
    )


@router.post("/signals/{sig_id}/defer")
def defer_signal(
    request: Request,
    project_id: int,
    sig_id: int,
    db: Session = Depends(get_db),
):
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)

    sig = db.query(Signal).filter(
        Signal.id == sig_id, Signal.project_id == project_id
    ).first()
    if not sig:
        return RedirectResponse(url=f"/projects/{project_id}/documents", status_code=303)

    run_id = sig.analysis_run_id
    since = utcnow()
    sig.status = "deferred"
    sig.reviewed_by = user.display_name or user.username
    sig.reviewed_at = utcnow()
    db.commit()

    # R-CAL-2: log analyst decision for calibration feedback loop
    try:
        from packages.decisions.services.signal_calibration_service import log_decision
        log_decision(db, sig_id, project_id, "deferred", decided_by=user.id)
    except Exception as _cal_err:
        logger.debug("calibration log (deferred): %s", _cal_err)

    return _arbitration_answer(request, db, project_id, sig, since,
                               f"/projects/{project_id}/documents/analysis/{run_id}/review")


# ── On-demand score proposal — analyst arbitration only ───────────────────

@router.post("/signals/{sig_id}/score-proposal")
def generate_signal_score_proposal(
    request: Request,
    project_id: int,
    sig_id: int,
    db: Session = Depends(get_db),
):
    """Generate a score proposal for a validated signal, on analyst request only.

    Unlike the legacy analysis run which auto-generated proposals, this endpoint
    is triggered explicitly by the analyst after signal validation.
    Returns JSON so it can be called from the review page without a page reload.
    """
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"ok": False, "error": "Unauthenticated"}, status_code=401)

    sig = db.query(Signal).filter(
        Signal.id == sig_id, Signal.project_id == project_id
    ).first()
    if not sig:
        return JSONResponse({"ok": False, "error": "Signal not found"}, status_code=404)
    if sig.status not in ("validated", "reformulated"):
        return JSONResponse(
            {"ok": False, "error": "Score proposal only available on validated signals"},
            status_code=400,
        )
    if not sig.dc_anchor_id:
        return JSONResponse(
            {"ok": False, "error": "Signal has no DC anchor — cannot compute score"},
            status_code=400,
        )

    # Gather evidence: passages from this signal's run that mention the DC anchor
    from core.models import EvidenceLink
    ev_links = (
        db.query(EvidenceLink)
        .filter(
            EvidenceLink.analysis_run_id == sig.analysis_run_id,
            EvidenceLink.entity_id == sig.dc_anchor_id,
        )
        .limit(8)
        .all()
    )
    evidence_passages = []
    for ev in ev_links:
        passage = db.query(DocumentPassage).filter(DocumentPassage.id == ev.passage_id).first()
        if passage:
            doc_title = passage.document.title if passage.document else "?"
            evidence_passages.append({
                "content": passage.content[:600],
                "doc_title": doc_title,
                "page": passage.page_number or "?",
            })

    # Fallback: use the signal's own raw excerpt if no evidence links found
    if not evidence_passages and sig.raw_excerpt:
        evidence_passages.append({
            "content": sig.raw_excerpt,
            "doc_title": "Signal excerpt",
            "page": "?",
        })

    if not evidence_passages:
        return JSONResponse(
            {"ok": False, "error": "No evidence passages found for this DC anchor"},
            status_code=404,
        )

    # Resolve DC anchor name
    dc_node = db.query(DOMNode).filter(DOMNode.id == sig.dc_anchor_id).first()
    dc_name = dc_node.label_en if dc_node else sig.dc_anchor_id

    # Resolve signal description as "source" for the scoring prompt
    source_name = (sig.final_desc or sig.proposed_desc or sig.description or "")[:120]

    # Call generate_score_proposal
    api_key = get_api_key(db)
    from core.pipeline._anthropic import unavailable_reason
    reason = unavailable_reason(db, api_key)          # a local engine needs no key
    if reason:
        return JSONResponse({"ok": False, "error": reason}, status_code=400)

    try:
        result = generate_score_proposal(
            source_name=source_name,
            source_id=str(sig_id),
            target_name=dc_name,
            target_id=sig.dc_anchor_id,
            matrix_type="bp_dc",   # signals anchor on DC — closest matrix type
            evidence_passages=evidence_passages,
            api_key=api_key,
        )
    except Exception:
        logging.getLogger("strada.documents").exception("score_from_signals failed")
        return JSONResponse({"ok": False, "error": "Scoring failed — check server logs"}, status_code=500)

    proposed_score = result.get("proposed_score", 0)
    confidence = result.get("confidence_level", "low")
    reasoning = result.get("reasoning", "")

    log_action(
        db, user, "scored",
        f"Score proposal generated on demand for signal #{sig_id} → DC {sig.dc_anchor_id}: {proposed_score}/4",
        entity_type="signal", entity_id=str(sig_id), project_id=project_id,
    )

    return JSONResponse({
        "ok": True,
        "signal_id": sig_id,
        "dc_anchor_id": sig.dc_anchor_id,
        "dc_name": dc_name,
        "proposed_score": proposed_score,
        "confidence": confidence,
        "reasoning": reasoning,
    })


# ── Legacy node-proposal routes — redirect to Signal routes ────────────────

@router.post("/node-proposals/{np_id}/validate")
async def validate_node_proposal(request: Request, project_id: int, np_id: int, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user: return RedirectResponse(url="/login", status_code=303)
    """Legacy redirect — Signals are the new node-proposals."""
    return await validate_signal(request, project_id, np_id, db)


@router.post("/node-proposals/{np_id}/reject")
async def reject_node_proposal(request: Request, project_id: int, np_id: int, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user: return RedirectResponse(url="/login", status_code=303)
    return await reject_signal(request, project_id, np_id, db)


@router.post("/node-proposals/{np_id}/reformulate")
async def reformulate_node_proposal(request: Request, project_id: int, np_id: int, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if not user: return RedirectResponse(url="/login", status_code=303)
    return await reformulate_signal(request, project_id, np_id, db)


@router.post("/analysis/{run_id}/delete")
def delete_run(
    request: Request,
    project_id: int,
    run_id: int,
    db: Session = Depends(get_db),
):
    """Delete an analysis run and all its proposals/reviews."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)

    from packages.documents.services import analysis_service
    run = db.query(AnalysisRun).filter(AnalysisRun.id == run_id, AnalysisRun.project_id == project_id).first()
    if run:
        number, label = run.run_number, run.label
        if run.status == "running":        # its thread is still writing signals into it
            return RedirectResponse(url=f"/projects/{project_id}/documents?msg=run_working", status_code=303)
        try:
            analysis_service.delete_run(db, run)
        except Exception:
            db.rollback()
            logger.exception("delete_run failed run=%d", run_id)
            return RedirectResponse(url=f"/projects/{project_id}/documents?msg=run_not_deleted", status_code=303)
        log_action(
            db, user, "deleted",
            f"Deleted analysis run #{number} '{label}'",
            entity_type="analysis_run", entity_id=str(run_id), project_id=project_id,
        )
        db.commit()

    return RedirectResponse(url=f"/projects/{project_id}/documents", status_code=303)


# ──────────────────────────────────────────────
# Re-run (clone a completed run as new pending)
# ──────────────────────────────────────────────

@router.post("/analysis/{run_id}/rerun")
def rerun(
    request: Request,
    project_id: int,
    run_id: int,
    db: Session = Depends(get_db),
):
    """Create a new run from the same corpus snapshot and execute it immediately."""
    user = get_current_user(request, db)
    if not user:
        return RedirectResponse(url="/login", status_code=303)

    source = db.query(AnalysisRun).filter(AnalysisRun.id == run_id, AnalysisRun.project_id == project_id).first()
    if not source:
        return RedirectResponse(url=f"/projects/{project_id}/documents", status_code=303)

    from packages.documents.services import replay_service
    if source.is_shadow:
        return RedirectResponse(url=f"/projects/{project_id}/documents/corpus/{run_id}", status_code=303)
    new_run, corpus = replay_service.create_rerun(db, source=source, user_id=user.id)
    log_action(
        db, user, "created",
        f"Created re-run #{new_run.run_number} from run #{source.run_number}",
        entity_type="analysis_run", entity_id=str(new_run.id), project_id=project_id,
    )
    db.commit()
    new_run_id = new_run.id
    api_key = get_api_key(db)
    from core.pipeline._anthropic import unavailable_reason
    reason = unavailable_reason(db, api_key)
    if reason:                                        # say so on the run: it must not stay pending for ever
        new_run.status, new_run.error_message = "failed", reason
        db.commit()
    db.close()

    if not reason:
        def _bg_rerun():
            from core.database import SessionLocal
            db2 = SessionLocal()
            try:
                replay_service.execute_rerun(db2, run_id=new_run_id, corpus=corpus, api_key=api_key)
            except Exception as e:
                try:
                    db2.rollback()
                    run2 = db2.query(AnalysisRun).filter(AnalysisRun.id == new_run_id).first()
                    if run2:
                        run2.status = "failed"
                        run2.error_message = internal_error_ref(e)
                        db2.commit()
                except Exception as _db2_e:
                    logger.warning("background thread: could not persist error status to DB: %s", _db2_e)
            finally:
                db2.close()

        threading.Thread(target=_bg_rerun, daemon=True, name=f"signal-rerun-{new_run_id}").start()

    return RedirectResponse(url=f"/projects/{project_id}/documents", status_code=303)


# ──────────────────────────────────────────────
# Corpus Run (multi-document, ordered)
# ──────────────────────────────────────────────



# ── WP4 — Decision Case integration ─────────────────────────────────────────

@router.post("/signals/{sig_id}/create-decision-case")
async def create_decision_case_from_signal(
    request: Request,
    project_id: int,
    sig_id: int,
    db: Session = Depends(get_db),
):
    """
    Create a Decision Case from a validated or reformulated Signal.

    Only validated/reformulated signals are eligible — proposed/deferred/rejected
    signals cannot be the source of a case because their information has not yet
    been accepted as governing evidence.

    Invariant: one active (non-closed, non-abandoned) case per signal.
    Returns 409 if such a case already exists, with the existing case ID.

    Pre-fills:
      - title from signal description (truncated) or dc_anchor_id
      - trigger_type = continuous
      - severity derived from signal intensity (high/critical) or None
      - signal_id FK
      - impact_scope from dc_anchor_id
      - collection_run_id from signal if present

    Optional JSON body (all fields optional):
      - title       (str) override auto-title
      - severity    low | medium | high | critical
      - description (str) additional context
    """
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    sig = db.query(Signal).filter(
        Signal.id == sig_id,
        Signal.project_id == project_id,
    ).first()
    if not sig:
        return JSONResponse({"error": "Signal not found"}, status_code=404)

    if sig.status not in ("validated", "reformulated"):
        return JSONResponse(
            {
                "error": (
                    f"Signal is '{sig.status}'. Only validated or reformulated "
                    "signals can generate a Decision Case."
                )
            },
            status_code=409,
        )

    # One-active-case invariant
    existing = (
        db.query(DecisionCase)
        .filter(
            DecisionCase.signal_id  == sig_id,
            DecisionCase.project_id == project_id,
            DecisionCase.status.notin_(["closed", "abandoned"]),
        )
        .first()
    )
    if existing:
        return JSONResponse(
            {
                "error":   f"Signal #{sig_id} already has an active Decision Case.",
                "case_id": existing.id,
                "status":  existing.status,
            },
            status_code=409,
        )

    # Optional body overrides
    body = {}
    if request.headers.get("content-type", "").startswith("application/json"):
        try:
            body = await request.json()
        except Exception as _e:
            logger.debug("signal route: could not parse JSON body: %s", _e)
            body = {}

    # Auto-derive title from signal
    auto_title = (
        (sig.final_desc or sig.proposed_desc or "").strip()[:100]
        or (sig.dc_anchor_id or f"Signal #{sig_id}")
    )
    title = (body.get("title") or "").strip() or f"[Signal #{sig_id}] {auto_title}"

    # Auto-derive severity from intensity
    intensity_map = {
        "very_high": "critical",
        "high":      "high",
        "medium":    "medium",
        "low":       "low",
    }
    auto_severity = intensity_map.get((sig.intensity or "").lower())
    severity = body.get("severity") or auto_severity

    case = DecisionCase(
        project_id        = project_id,
        collection_run_id = getattr(sig, "collection_run_id", None),
        signal_id         = sig_id,
        tension_id        = None,
        trigger_type      = "continuous",
        severity          = severity,
        impact_scope      = sig.dc_anchor_id or None,
        title             = title,
        description       = (body.get("description") or "").strip() or None,
        owner_id          = user.id,
        status            = "draft",
        tenant_id         = getattr(user, "tenant_id", "default") or "default",
        created_by        = user.id,
        created_at        = utcnow(),
        updated_at        = utcnow(),
    )
    db.add(case)
    db.flush()

    # Auto-create empty CausalTree v1
    from core.models import CausalTree
    tree = CausalTree(
        case_id        = case.id,
        version        = 1,
        is_current     = True,
        auto_generated = True,
        created_by     = user.id,
        created_at     = utcnow(),
    )
    db.add(tree)

    log_action(
        db, user, "created",
        f"Decision Case #{case.id} created from Signal #{sig_id} (DC: {sig.dc_anchor_id or '—'})",
        entity_type="decision_case",
        entity_id=str(case.id),
        project_id=project_id,
    )
    db.commit()
    db.refresh(case)

    logger.info(
        "Decision Case #%d created from Signal #%d (project=%d, user=%d)",
        case.id, sig_id, project_id, user.id,
    )
    return JSONResponse(
        {
            "case_id":    case.id,
            "status":     case.status,
            "title":      case.title,
            "redirect":   f"/projects/{project_id}/decisions/{case.id}",
        },
        status_code=201,
    )


@router.post("/signals/{sig_id}/active-decision-case")
def get_active_decision_case_for_signal(
    request: Request,
    project_id: int,
    sig_id: int,
    db: Session = Depends(get_db),
):
    """
    Return the active Decision Case for a signal, if one exists.
    Used by the UI badge to show the Open Case link without a full page reload.
    Returns 404 if no active case exists.
    """
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    case = (
        db.query(DecisionCase)
        .filter(
            DecisionCase.signal_id  == sig_id,
            DecisionCase.project_id == project_id,
            DecisionCase.status.notin_(["closed", "abandoned"]),
        )
        .first()
    )
    if not case:
        return JSONResponse({"error": "No active case"}, status_code=404)

    return JSONResponse({
        "case_id": case.id,
        "status":  case.status,
        "title":   case.title,
        "url":     f"/projects/{project_id}/decisions/{case.id}",
    })


# ── WP4 tension endpoint — paste into signal_routes.py OR a new tensions route file ──

@router.post("/tensions/{tension_id}/create-decision-case")
async def create_decision_case_from_tension(
    request: Request,
    project_id: int,
    tension_id: int,
    db: Session = Depends(get_db),
):
    """
    Create a Decision Case from an active SignalTension.

    Only active (non-resolved) tensions are eligible.

    Invariant: one active case per tension.
    Returns 409 if one already exists.

    Pre-fills:
      - title from dc_anchor_id and tension reason
      - trigger_type = continuous
      - severity = high (tensions are structural contradictions by definition)
      - tension_id FK
      - impact_scope from dc_anchor_id

    Note: the tensions router prefix in signal_routes.py is
    /projects/{project_id}/documents — so the full URL is:
      POST /projects/{project_id}/documents/tensions/{tension_id}/create-decision-case
    """
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    tension = db.query(SignalTension).filter(
        SignalTension.id         == tension_id,
        SignalTension.project_id == project_id,
    ).first()
    if not tension:
        return JSONResponse({"error": "Tension not found"}, status_code=404)

    if getattr(tension, "resolved_at", None) is not None:
        return JSONResponse(
            {"error": "Tension is already resolved. Only active tensions can generate a Decision Case."},
            status_code=409,
        )

    # One-active-case invariant
    existing = (
        db.query(DecisionCase)
        .filter(
            DecisionCase.tension_id == tension_id,
            DecisionCase.project_id == project_id,
            DecisionCase.status.notin_(["closed", "abandoned"]),
        )
        .first()
    )
    if existing:
        return JSONResponse(
            {
                "error":   f"Tension #{tension_id} already has an active Decision Case.",
                "case_id": existing.id,
                "status":  existing.status,
            },
            status_code=409,
        )

    body = {}
    if request.headers.get("content-type", "").startswith("application/json"):
        try:
            body = await request.json()
        except Exception as _e:
            logger.debug("tension route: could not parse JSON body: %s", _e)
            body = {}

    dc_anchor = getattr(tension, "dc_anchor_id", None) or "unknown DC"
    reason_snippet = (getattr(tension, "reason", None) or "")[:80]
    auto_title = f"[Tension #{tension_id}] Contradiction on {dc_anchor}"
    if reason_snippet:
        auto_title = f"[Tension #{tension_id}] {reason_snippet}"
    title = (body.get("title") or "").strip() or auto_title

    case = DecisionCase(
        project_id        = project_id,
        collection_run_id = None,
        signal_id         = None,
        tension_id        = tension_id,
        trigger_type      = "continuous",
        severity          = body.get("severity") or "high",
        impact_scope      = dc_anchor,
        title             = title,
        description       = (body.get("description") or "").strip() or None,
        owner_id          = user.id,
        status            = "draft",
        tenant_id         = getattr(user, "tenant_id", "default") or "default",
        created_by        = user.id,
        created_at        = utcnow(),
        updated_at        = utcnow(),
    )
    db.add(case)
    db.flush()

    from core.models import CausalTree
    tree = CausalTree(
        case_id        = case.id,
        version        = 1,
        is_current     = True,
        auto_generated = True,
        created_by     = user.id,
        created_at     = utcnow(),
    )
    db.add(tree)

    log_action(
        db, user, "created",
        f"Decision Case #{case.id} created from Tension #{tension_id} (DC: {dc_anchor})",
        entity_type="decision_case",
        entity_id=str(case.id),
        project_id=project_id,
    )
    db.commit()
    db.refresh(case)

    logger.info(
        "Decision Case #%d created from Tension #%d (project=%d, user=%d)",
        case.id, tension_id, project_id, user.id,
    )
    return JSONResponse(
        {
            "case_id":  case.id,
            "status":   case.status,
            "title":    case.title,
            "redirect": f"/projects/{project_id}/decisions/{case.id}",
        },
        status_code=201,
    )


@router.post("/tensions/{tension_id}/active-decision-case")
def get_active_decision_case_for_tension(
    request: Request,
    project_id: int,
    tension_id: int,
    db: Session = Depends(get_db),
):
    """
    Return the active Decision Case for a tension, if one exists.
    Used by the badge JS on page load. Returns 404 if no active case.
    """
    user = get_current_user(request, db)
    if not user:
        return JSONResponse({"error": "Not authenticated"}, status_code=401)

    case = (
        db.query(DecisionCase)
        .filter(
            DecisionCase.tension_id == tension_id,
            DecisionCase.project_id == project_id,
            DecisionCase.status.notin_(["closed", "abandoned"]),
        )
        .first()
    )
    if not case:
        return JSONResponse({"error": "No active case"}, status_code=404)

    return JSONResponse({
        "case_id": case.id,
        "status":  case.status,
        "title":   case.title,
        "url":     f"/projects/{project_id}/decisions/{case.id}",
    })
