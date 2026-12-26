"""
flux_service — continuous intake (V75-9, 15 Dec 2026).

A batch upload followed by a corpus run frames a project's start and the opening or close of a period. Between
them, information keeps arriving (e-mails, tickets, dropped files) that nobody launches a run for. The flux run is
that run: once a night, for the projects that enable it, a corpus run over the documents parsed since the last run
that read them ("Flux — <date>"). It is an ordinary run: review, closure, anchor check (V75-4), alignment state and
the value of the work apply as they are; its signals reach the analysts through "My work".

Cost (P5): only documents never read by a run are analysed, after the mail triage has set aside automatic
messages and quoted history; nothing runs when nothing arrived.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from datetime import date, datetime
from typing import Optional

from sqlalchemy.orm import Session

from core.ai_json import safe_json_field
from core.timeutil import utcnow

logger = logging.getLogger("strada.flux")

SETTING_KEY = "flux.enabled.{project_id}"
SINCE_KEY = "flux.since.{project_id}"
TENANT = "default"
RUN_HOUR = int(os.environ.get("STRADA_FLUX_HOUR", "2"))           # local hour of the nightly run
LABEL = "Flux — {day}"


# ── Settings ─────────────────────────────────────────────────────────────────────────────────────────────

def is_enabled(db: Session, project_id: int) -> bool:
    from packages.settings.services.settings_service import get_setting
    return str(get_setting(db, tenant_id=TENANT, key=SETTING_KEY.format(project_id=project_id),
                           default="")).lower() in ("1", "true", "on")


def set_enabled(db: Session, project_id: int, on: bool, user_id: Optional[int] = None) -> None:
    """Enable or disable the nightly flux run of a project (the caller commits). Enabling sets the start of the
    flux to now when none is set: the flux reads what arrives from then on, never the project's backlog."""
    from packages.settings.services.settings_service import get_setting, set_setting
    set_setting(db, tenant_id=TENANT, key=SETTING_KEY.format(project_id=project_id),
                value="1" if on else "0", updated_by=user_id)
    key = SINCE_KEY.format(project_id=project_id)
    if on and not get_setting(db, tenant_id=TENANT, key=key, default=""):
        set_setting(db, tenant_id=TENANT, key=key, value=utcnow().isoformat(),
                    updated_by=user_id)


def flux_start(db: Session, project_id: int) -> Optional[datetime]:
    """The moment the flux was enabled: files uploaded by hand from then on belong to the flux. None if never."""
    from packages.settings.services.settings_service import get_setting
    raw = get_setting(db, tenant_id=TENANT, key=SINCE_KEY.format(project_id=project_id), default="")
    try:
        return datetime.fromisoformat(str(raw)) if raw else None
    except ValueError:
        logger.warning("flux: unreadable start %r for project %d", raw, project_id)
        return None


# ── What a flux run reads ────────────────────────────────────────────────────────────────────────────────

def read_documents(db: Session, project_id: int) -> set:
    """Ids of the documents a run of the project has already read (failed runs excepted)."""
    from core.models import AnalysisRun
    out: set = set()
    for (ids,) in db.query(AnalysisRun.document_ids).filter(AnalysisRun.project_id == project_id,
                                                            AnalysisRun.status != "failed",
                                                            AnalysisRun.is_shadow.isnot(True)).all():   # replays
        out.update(int(i) for i in safe_json_field(ids, default=[], expect_type=list) if str(i).isdigit())
    return out


# Channels that are a flow by nature: the connectors. Not "email_unknown": that is how the arrival journal's
# back-fill dates e-mails dropped as files (15 Dec 2026: 4,697 such rows in the UAT project, read as a flow).
FLOW_CHANNELS = ("email_imap", "email_webhook", "email_gmail", "email_outlook",
                 "ticket_jira", "ticket_servicenow", "ticket_ado", "ticket_azure", "ticket_generic")


def pending_documents(db: Session, project_id: int) -> list:
    """Parsed documents with passages that no run has read yet and that belong to the flux: received through a
    continuous channel (e-mail, ticket), or uploaded by hand since the flux was enabled. In arrival order. The
    backlog of a project is the work of a batch corpus run, not of the flux (15 Dec 2026: the first flux run took
    the 2,368 documents of the UAT corpus that no run had read)."""
    from sqlalchemy import or_
    from core.models import IngestionEvent, ProjectDocument
    start = flux_start(db, project_id)
    flow = (db.query(IngestionEvent.document_id).filter(
        IngestionEvent.project_id == project_id, IngestionEvent.document_id.isnot(None),
        IngestionEvent.channel.in_(FLOW_CHANNELS)))
    cond = ProjectDocument.id.in_(flow)
    if start is not None:
        cond = or_(cond, ProjectDocument.uploaded_at >= start)
    done = read_documents(db, project_id)
    docs = (db.query(ProjectDocument).filter(ProjectDocument.project_id == project_id,
                                             ProjectDocument.status == "parsed",
                                             ProjectDocument.passage_count > 0, cond)
            .order_by(ProjectDocument.uploaded_at, ProjectDocument.id).all())
    return [d for d in docs if d.id not in done]


def state(db: Session, project_id: int) -> dict:
    """{"enabled", "pending", "last"}: what the project settings and the analyst's page show."""
    from core.models import AnalysisRun
    last = (db.query(AnalysisRun).filter(AnalysisRun.project_id == project_id, AnalysisRun.label.like("Flux — %"))
            .order_by(AnalysisRun.id.desc()).first())
    return {"enabled": is_enabled(db, project_id), "pending": len(pending_documents(db, project_id)),
            "last": {"id": last.id, "label": last.label, "status": last.status,
                     "signals": last.signals_created or 0} if last else None,
            "hour": RUN_HOUR}


# ── The run ──────────────────────────────────────────────────────────────────────────────────────────────

def _launcher(db: Session, project_id: int) -> Optional[int]:
    from packages.email_ingestion.services.ingestion_service import _ingestion_user_id
    return _ingestion_user_id(db, project_id)


def _api_key(db: Session) -> str:
    """The key the corpus run needs; a local Ollama backend runs without one."""
    from core.api_helpers import get_api_key
    from core.pipeline._anthropic import BACKEND_OLLAMA, _get_backend_config
    key = get_api_key(db)
    if not key and _get_backend_config(db).get("backend") == BACKEND_OLLAMA:
        key = "local"
    return key


def create_flux_run(db: Session, project_id: int, today: Optional[date] = None) -> Optional[int]:
    """Create the flux run of the day over the pending documents (commits). None when nothing is pending."""
    from packages.documents.services import corpus_service
    docs = pending_documents(db, project_id)
    user_id = _launcher(db, project_id)
    if not docs or user_id is None:
        return None
    res = corpus_service.create_corpus_run(
        db, project_id=project_id, launched_by=user_id, document_ids=[d.id for d in docs],
        label=LABEL.format(day=(today or date.today()).isoformat()),
        description="Continuous intake: the documents that arrived since the last run that read them.",
        analysis_mode="signal_detection")
    if res.get("error"):
        logger.warning("flux: project %d — %s", project_id, res["error"])
        return None
    db.commit()
    return res["run_id"]


def run_flux(db: Session, project_id: int, today: Optional[date] = None) -> Optional[dict]:
    """Create and execute the flux run of a project. Returns the run result, or None when nothing arrived."""
    from packages.documents.services import corpus_service
    run_id = create_flux_run(db, project_id, today)
    if run_id is None:
        return None
    result = corpus_service.execute_corpus_run(db, run_id=run_id, project_id=project_id, api_key=_api_key(db))
    db.commit()
    notify_holders(db, project_id, run_id)
    db.commit()
    logger.info("flux: project %d run #%d — %s", project_id, run_id,
                {k: result.get(k) for k in ("status", "total_signals", "error")})
    return dict(result, run_id=run_id)


def run_all(db: Session, today: Optional[date] = None) -> dict:
    """{project id: result} for every project that enables the flux run."""
    from core.models import Project
    out = {}
    for (pid,) in db.query(Project.id).all():
        if is_enabled(db, pid):
            try:
                out[pid] = run_flux(db, pid, today)
            except Exception as exc:          # one project must not stop the others
                db.rollback()
                logger.warning("flux: project %d failed — %s", pid, exc)
                out[pid] = {"error": str(exc)}
    return out


# ── Alerts ───────────────────────────────────────────────────────────────────────────────────────────────

def notify_holders(db: Session, project_id: int, run_id: int) -> int:
    """Tell the DC holder at once (in-app notification; the e-mail digest carries it when SMTP is set) about the
    strong signals of a flux run and the ruptures they opened; a DC without holder goes to the project admins. Weak
    signals wait in My work. Returns the number of notifications."""
    from core.models import ProjectMember, ProjectNotification, Signal, SignalTension
    from packages.projects.services.setup_service import signal_holders
    sigs = db.query(Signal).filter(Signal.project_id == project_id, Signal.analysis_run_id == run_id).all()
    ids = [s.id for s in sigs]
    ruptured = {t.signal_a_id for t in db.query(SignalTension).filter(
        SignalTension.signal_a_id.in_(ids), SignalTension.kind == "rupture").all()} if ids else set()
    urgent = [s for s in sigs if s.id in ruptured or s.is_strong]
    if not urgent:
        return 0
    holders = signal_holders(db, project_id, [s.id for s in urgent])
    admins = [u for (u,) in db.query(ProjectMember.user_id).filter(ProjectMember.project_id == project_id,
                                                                   ProjectMember.role == "admin").all()]
    n = 0
    for s in urgent:
        kind = "rupture" if s.id in ruptured else "strong signal"
        for rid in sorted(holders.get(s.id) or admins):
            db.add(ProjectNotification(
                project_id=project_id, recipient_id=rid, sender_id=None, type="flux_alert",
                object_type="signal", object_id=str(s.id),
                message=f"Flux: {kind} on {s.dc_anchor_id or 'a DC to identify'} — {(s.description or '')[:160]}"))
            n += 1
    return n


# ── Nightly scheduler ────────────────────────────────────────────────────────────────────────────────────

_thread: Optional[threading.Thread] = None
_lock = threading.Lock()
_last_day: Optional[date] = None


def _tick(now: Optional[datetime] = None) -> bool:
    """Run the flux of the day once, at RUN_HOUR or later. Returns True when it ran."""
    global _last_day
    now = now or datetime.now()
    if now.hour < RUN_HOUR or _last_day == now.date():
        return False
    _last_day = now.date()
    from core.database import SessionLocal
    db = SessionLocal()
    try:
        run_all(db, now.date())
    finally:
        db.close()
    return True


def _loop() -> None:
    while True:
        try:
            _tick()
        except Exception as exc:
            logger.warning("flux scheduler: %s", exc)
        time.sleep(300)


def start_scheduler() -> None:
    """Start the nightly flux thread once (called at startup)."""
    global _thread, _last_day
    with _lock:
        if _thread and _thread.is_alive():
            return
        if datetime.now().hour >= RUN_HOUR:
            _last_day = date.today()          # a start during the day waits for the next night
        _thread = threading.Thread(target=_loop, name="flux-scheduler", daemon=True)
        _thread.start()
        logger.info("Flux scheduler started (nightly at %02d:00)", RUN_HOUR)
