"""STRADA-DOM FastAPI Application."""

import os
import logging
import warnings

# Suppress Pydantic v2.13+ UnsupportedFieldAttributeWarning triggered by FastAPI
# Form() parameters — cosmetic only, no functional impact. Remove once FastAPI
# ships a compatible release.
warnings.filterwarnings(
    "ignore",
    message="The 'alias' attribute.*was provided to the `Field\\(\\)` function",
    category=UserWarning,
)

from packages.core import __version__ as STRADA_VERSION
from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from core.i18n import install_on_environment
from fastapi.responses import HTMLResponse, RedirectResponse

from core.database import init_database, SessionLocal
from core.taxonomy import load_taxonomy
from core.auth import get_current_user, ensure_admin_exists, SESSION_COOKIE

from api.routes.projects_pkg        import router as projects_router, api_router as projects_api_router
from api.routes.nodes import router as nodes_router
from api.routes.capability_roadmap import router as capability_roadmap_router
from api.routes.reference_proposals import router as reference_proposals_router
from api.routes.critical_path import router as critical_path_router
from api.routes.taxonomy import router as taxonomy_router
from api.routes.matrix       import router as matrix_router
from api.routes.matrix_batch import router as matrix_batch_router
from api.routes.auth      import router as auth_router
from api.routes.api_usage import router as api_usage_router
from api.routes.rag_index import router as rag_index_router
from api.routes.llm_tuning import router as llm_tuning_router
from api.routes.import_data import router as import_router
# documents.py split into 5 focused modules (v0.44)
from api.routes.documents_crud  import router as documents_router
from api.routes.analysis_routes import router as analysis_router
from api.routes.signal_routes   import router as signal_router
from api.routes.corpus_routes   import router as corpus_router, doc_types_router
from api.routes.whatif_routes   import router as whatif_router
from api.routes.structure_routes import router as structure_router
from api.routes.readiness_routes import router as readiness_router
from api.routes.analyst_routes import router as analyst_router
from api.routes.semantic_routes import router as semantic_router
from api.routes.diagnosis_routes import router as diagnosis_router
from api.routes.metadata_routes import router as metadata_router
from api.routes.lexicon import router as lexicon_router
from api.routes.glossary import router as glossary_router
from api.routes.dc_matrix import router as dc_matrix_router
from api.routes.org_units import router as org_units_router
from api.routes.decisions            import router as decisions_router
from api.routes.continuity           import router as continuity_router
from api.routes.continuity_pages     import router as continuity_pages_router
from api.routes.training              import router as training_router
from api.routes.decision_page_routes import router as decision_pages_router
from api.routes.decision_workbench_routes import router as decision_workbench_router
from packages.email_ingestion.api.v1  import router as email_ingestion_project_api, system_router as email_ingestion_system_api
from packages.email_ingestion.api.web import router as email_ingestion_web
from api.routes.onboarding            import router as onboarding_router

# Modular packages — API v1
from packages.glossary.api.v1 import router as glossary_api_v1
from packages.glossary.api.skos_v1 import router as skos_mappings_api_v1
from packages.projects.api.v1 import router as projects_api_v1
from packages.matrices.api.v1 import router as matrices_api_v1
from packages.settings.api.v1 import router as settings_api_v1
from packages.documents.api.v1 import router as documents_api_v1, catalog_router as document_types_api_v1
from packages.documents.api.signal_quality_v1 import router as signal_quality_api
from packages.import_wizard.api.v1 import router as import_api_v1
from packages.taxonomy.api.v1 import router as taxonomy_api_v1
from packages.dc_dashboard.api.v1 import router as dc_dashboard_api_v1
from packages.documents.api.tensions_v1 import router as tensions_api_v1
from packages.projects.api.scopes_v1 import router as scopes_api_v1
from packages.excom.api.v1 import router as excom_api_v1
from packages.excom.api.excom_summary_v1 import router as excom_summary_router
from packages.documents.api.stakeholders_v1 import router as stakeholders_api_v1
from packages.tif.api.tif_v1 import router as tif_api_v1
from packages.stakeholders.api.v1 import router as stakeholders_pkg_api_v1
from packages.collection_runs.api.v1 import router as collection_runs_api_v1
from packages.documents.api.annotations_v1 import router as annotations_api_v1

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# ── Private helpers ───────────────────────────────────────────────────────────

def _configure_templates(app: FastAPI) -> None:
    """Mount static files and configure Jinja2 templates (i18n + custom filters)."""
    import json as _json
    import markupsafe as _markupsafe

    static_dir    = os.path.join(BASE_DIR, "web", "static")
    templates_dir = os.path.join(BASE_DIR, "web", "templates")

    app.mount("/static", StaticFiles(directory=static_dir), name="static")

    def csrf_context_processor(request) -> dict:
        try:
            token = getattr(request.state, "csrf_token", "")
        except Exception as _e:
            logging.getLogger("strada.startup").debug("csrf_context_processor: %s", _e)
            token = ""
        return {"csrf_token": token}

    def i18n_context_processor(request) -> dict:
        """
        Inject request-scoped _/gettext/ngettext into the template context.

        This is the safe replacement for mutating the shared Jinja
        Environment's globals per request (see core.i18n.install_on_environment
        docstring): context_processors run per-render and their return value
        is merged into that single render's context, which Jinja resolves
        *before* env.globals — so it can never be clobbered by a concurrent
        request racing to set a different language on the shared env, which
        was the actual root cause of pages showing a mix of languages when
        multiple requests overlap under async/concurrent handling.
        """
        from core.i18n import get_translation_globals
        lang = getattr(request.state, "lang", None) or "en"
        return get_translation_globals(lang)

    app.state.templates = Jinja2Templates(
        directory=templates_dir,
        context_processors=[csrf_context_processor, i18n_context_processor],
    )

    # Global template variables
    app.state.templates.env.globals["strada_version"] = STRADA_VERSION
    from core.csp import csp_nonce as _csp_nonce
    app.state.templates.env.globals["csp_nonce"] = _csp_nonce

    # i18n: install gettext extension — English default, overridden per-request in middleware
    app.state.templates.env.add_extension("jinja2.ext.i18n")
    install_on_environment(app.state.templates.env, "en")

    # Custom Jinja2 filters
    _filter_log = logging.getLogger("strada.startup")

    def _from_json(value, default=None):
        if not value:
            return default if default is not None else []
        try:
            return _json.loads(value)
        except (ValueError, TypeError) as _e:
            _filter_log.debug("from_json filter: invalid JSON value: %s", _e)
            return default if default is not None else []

    app.state.templates.env.filters["from_json"] = _from_json

    def _format_date(value, fmt: str = "%Y-%m-%d", default: str = "—") -> str:
        """Render a date value as a string regardless of whether it is a
        datetime object, an ISO string, or None.

        Usage in templates:  {{ h.changed_at | format_date }}
        """
        if value is None:
            return default
        if hasattr(value, "strftime"):
            return value.strftime(fmt)
        s = str(value)
        if not s:
            return default
        # ISO string: return first 10 chars (YYYY-MM-DD)
        return s[:10]

    app.state.templates.env.filters["format_date"] = _format_date

    def _htmlattr_json(value):
        """
        JSON-encode a value for safe embedding inside a double-quoted HTML
        attribute (e.g. onclick="fn({{ x|htmlattr_json }})").

        Plain `| tojson` is not safe here: it produces literal double quotes
        (JSON string syntax), which collide with the attribute's own double
        quotes and truncate it at the browser's HTML parser — the rest of
        the value leaks out as bogus extra attributes and the handler never
        fires. Manually escaping afterwards (`| tojson | replace('"','&quot;')`)
        doesn't work either: Jinja treats tojson's output as trusted Markup
        and re-escapes whatever you substitute into it via `replace`, so the
        `&quot;` you just inserted becomes `&amp;quot;` — still broken, even
        under `| safe`. Doing the JSON-encode-then-entity-escape in one
        atomic Python step and wrapping the *result* in Markup avoids both
        problems entirely.
        """
        # & first, so that an "&quot;" inside the data is not decoded by the browser into a quote
        # that would close the JS string (attribute XSS, ISO 25010 audit 28 Nov 2026).
        encoded = (_json.dumps(value).replace("&", "&amp;").replace('"', "&quot;")
                   .replace("'", "&#39;").replace("<", "&lt;").replace(">", "&gt;"))
        return _markupsafe.Markup(encoded)

    app.state.templates.env.filters["htmlattr_json"] = _htmlattr_json

    # Rich text (glossary definitions) and pre-serialised JSON placed in <script> blocks.
    from core.html_sanitize import sanitize_html as _sanitize_html, json_for_script as _json_for_script
    app.state.templates.env.filters["rich_html"] = lambda v: _markupsafe.Markup(_sanitize_html(v))
    app.state.templates.env.filters["json_script"] = lambda v: _markupsafe.Markup(_json_for_script(v))

    # Times of a signal (core/temporal.py): "2023 → 2026", and past / present / future today
    from core import temporal as _temporal
    app.state.templates.env.globals["period_label"] = _temporal.label
    app.state.templates.env.globals["period_position"] = _temporal.position


def _run_startup_tasks() -> None:
    """Run synchronous startup tasks: DB init, migrations, bootstrap, OWL load, lexicon."""
    log = logging.getLogger("strada.startup")

    # Database initialisation and migrations
    init_database()
    from core.database import engine as db_engine
    from migrations.runner import run_all_migrations
    run_all_migrations(db_engine)

    # Bootstrap admin user
    db = SessionLocal()
    try:
        ensure_admin_exists(db)
    finally:
        db.close()

    # Load DOM taxonomy from OWL
    from packages.core.config.settings import get_config
    owl_path = get_config().owl_path
    if os.path.exists(owl_path):
        db = SessionLocal()
        try:
            count = load_taxonomy(db, owl_path)
            log.info("DOM taxonomy loaded: %d nodes", count)
        finally:
            db.close()
    else:
        log.warning("OWL file not found at %s", owl_path)

    # Seed lexicon
    db = SessionLocal()
    try:
        from core.lexicon_loader import seed_lexicon
        seed_lexicon(db)
    finally:
        db.close()

    # Sessions end with the server (STRADA_KEEP_SESSIONS_ON_RESTART=1 keeps the unexpired ones)
    from core.auth import revoke_sessions_at_startup
    purged = revoke_sessions_at_startup()
    if purged:
        log.info("Revoked %d session(s) at startup", purged)

    # DC-DC taxonomy layer = the DOM OWL (typed relations, enabler contributions); idempotent, so a new
    # OWL version is picked up at the next start without a migration.
    try:
        from core.database import SessionLocal as _SLr
        from packages.readiness.services.relations_service import sync_taxonomy_from_owl
        _dbr = _SLr()
        try:
            _st = sync_taxonomy_from_owl(_dbr)
            from packages.readiness.services.reference_proposal_service import close_on_owl_load
            _closed = close_on_owl_load(_dbr)          # V75-8: accepted proposals now in the reference
            _dbr.commit()
            if _closed:
                log.info("%d accepted proposal(s) to the DOM model closed by the OWL load", _closed)
            if _st["added"] or _st["updated"] or _st["superseded"]:
                log.info("DC-DC relations synced from the OWL: %s", _st)
        finally:
            _dbr.close()
    except Exception as _sync_e:
        log.warning("DC-DC relation sync from the OWL skipped: %s", _sync_e)

    # Corpus runs execute in a thread of this process: none survives a restart. A run still marked
    # running / pending at startup is a ghost (it showed as "running" in the toast forever).
    try:
        from core.database import SessionLocal as _SL
        from core.models import AnalysisRun as _AR
        _db = _SL()
        try:
            ghosts = _db.query(_AR).filter(_AR.status.in_(("running", "pending"))).all()
            for _r in ghosts:
                _r.status = "failed"
                _r.completed_at = __import__("core.timeutil", fromlist=["utcnow"]).utcnow()
                _r.error_message = ("Interrupted by a server restart after "
                                    f"{_r.passages_done or 0}/{_r.passages_total or '?'} passages — relaunch it")
            _db.commit()
            if ghosts:
                log.warning("Marked %d corpus run(s) interrupted by the restart: %s",
                            len(ghosts), ", ".join(str(_r.id) for _r in ghosts))
        finally:
            _db.close()
    except Exception as _ghost_e:
        log.warning("Interrupted-run cleanup skipped: %s", _ghost_e)



def _start_background_services() -> None:
    """Start background threads and schedulers (failures are logged, not raised)."""
    log = logging.getLogger("strada.startup")

    # Restore API usage counter from DB (its periodic flush starts with the schedulers below)
    db = SessionLocal()
    try:
        from core.pipeline._anthropic import USAGE as _usage_counter
        _usage_counter.load_from_db(db)
    except Exception as _ue:
        log.debug("api_usage init: %s", _ue)
    finally:
        db.close()

    # Pre-warm configured RAG embedding model (non-blocking background thread)
    db = SessionLocal()
    try:
        from packages.settings.services.embedding_service import warm_up_active_model
        warm_up_active_model(db)
    except Exception as _emb_e:
        log.debug("embedding warm-up init: %s", _emb_e)
    finally:
        db.close()


    # Seed DOM glossary for all projects not yet seeded (FR-01-02)
    db = SessionLocal()
    try:
        from packages.glossary.services.glossary_seed_service import seed_all_unseeded_projects
        _seed_result = seed_all_unseeded_projects(db)
        if _seed_result.get("projects_seeded", 0) > 0:
            log.info("DOM glossary seeded for %d project(s)", _seed_result["projects_seeded"])
    except Exception as _seed_e:
        log.warning("glossary_seed startup failed: %s", _seed_e)
    finally:
        db.close()

    # Periodic schedulers poll the database from their own threads. Under the test suite the
    # database is a single shared in-memory connection: a scheduler tick in the middle of a test
    # breaks that test's transaction. STRADA_DISABLE_SCHEDULERS=1 (set by conftest.py) skips them.
    if os.environ.get("STRADA_DISABLE_SCHEDULERS", "").lower() in ("1", "true"):
        log.info("Periodic schedulers disabled (STRADA_DISABLE_SCHEDULERS)")
        return

    # Save the API usage counter every few minutes
    try:
        from core.pipeline._anthropic import USAGE as _usage_counter
        _usage_counter.start_flush_thread()
    except Exception as _ue:
        log.warning("API usage flush startup failed: %s", _ue)

    # Documents queued for background triage when the server stopped are queued again
    try:
        from packages.documents.services.ingestion_queue import resume_at_startup
        _n = resume_at_startup()
        if _n:
            log.info("Background triage resumed for %d queued document(s)", _n)
    except Exception as _ing_e:
        log.warning("Background triage resume skipped: %s", _ing_e)

    # Start email ingestion background scheduler
    from packages.email_ingestion.services.scheduler import start_scheduler
    start_scheduler()

    # Start the nightly flux run (V75-9: continuous intake)
    try:
        from packages.documents.services.flux_service import start_scheduler as start_flux_scheduler
        start_flux_scheduler()
    except Exception as _flux_e:
        log.warning("Flux scheduler startup failed: %s", _flux_e)

    # Start DOM-DL drift monitoring scheduler
    try:
        from packages.decisions.services.drift_scheduler import (
            start_scheduler as start_drift_scheduler,
        )
        start_drift_scheduler()
    except Exception as _drift_e:
        log.warning("Drift scheduler startup failed: %s", _drift_e)

    # Start LLM annotation reindex scheduler (WP-D)
    try:
        from packages.decisions.services.annotation_reindex_scheduler import (
            start_scheduler as start_annotation_reindex_scheduler,
        )
        start_annotation_reindex_scheduler()
    except Exception as _ann_e:
        log.warning("Annotation reindex scheduler startup failed: %s", _ann_e)

    # Start email digest scheduler (Option D P1)
    try:
        from packages.notifications.services.email_digest_scheduler import (
            start_scheduler as start_digest_scheduler,
        )
        start_digest_scheduler()
    except Exception as _digest_e:
        log.warning("Email digest scheduler startup failed: %s", _digest_e)

    # Start ticket ingestion polling scheduler (Sprint 2)
    try:
        from packages.ticket_ingestion.services.scheduler import (
            start_scheduler as start_ticket_scheduler,
        )
        start_ticket_scheduler()
    except Exception as _ticket_e:
        log.warning("Ticket ingestion scheduler startup failed: %s", _ticket_e)


def _register_middlewares(app: FastAPI) -> None:
    """Register all HTTP middlewares: security headers, auth, CSRF."""
    import secrets as _secrets

    # ── Security headers ──────────────────────────────────────────────────────
    @app.middleware("http")
    async def security_headers_middleware(request: Request, call_next):
        from core.csp import new_nonce, policy as _csp_policy
        nonce = new_nonce()                     # read by {{ csp_nonce() }} in the templates
        request.state.csp_nonce = nonce
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "SAMEORIGIN"
        response.headers["X-XSS-Protection"] = "1; mode=block"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = "geolocation=(), microphone=(), camera=()"
        # AUD-02: no 'unsafe-inline' for scripts — inline <script> blocks carry the nonce of this response,
        # event handlers are data-on-* attributes bound by /static/js/actions.js (script-src-attr 'none').
        response.headers["Content-Security-Policy"] = _csp_policy(nonce, request.url.path)
        if os.environ.get("STRADA_INSECURE_COOKIES", "").lower() not in ("1", "true"):
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        if request.url.path.startswith("/static/"):
            # Without Cache-Control a browser may reuse an old style.css / script for days after an
            # update (heuristic caching): Chrome then showed a different layout from Edge. "no-cache"
            # makes it revalidate every time — a 304 via ETag, so no real cost.
            response.headers["Cache-Control"] = "no-cache"
        return response

    # ── Auth middleware ───────────────────────────────────────────────────────
    # Public paths: liveness/status probes must answer without a session —
    # run.py polls /health at startup before any login can exist.
    PUBLIC_PATHS = {"/health", "/api/v1/status"}

    @app.middleware("http")
    async def auth_middleware(request: Request, call_next):
        path = request.url.path

        if path.startswith("/static") or path == "/login" or path in PUBLIC_PATHS:
            return await call_next(request)

        if path == "/login" and request.method == "POST":
            return await call_next(request)

        # NOTE: API endpoints are protected via require_api_user() dependency in each router.
        # The middleware returns 401 JSON (not redirect) for unauthenticated API calls.

        # AUTH-01: resolve user_id from any of the 3 auth methods
        user_id = None

        # 1. Bearer JWT
        auth_header = request.headers.get("Authorization", "")
        if auth_header.startswith("Bearer "):
            from packages.core.auth.jwt_service import validate_jwt
            payload = validate_jwt(auth_header[7:].strip())
            if payload:
                try:
                    user_id = int(payload["sub"])
                except (KeyError, ValueError):
                    pass

        # 2. X-API-Key
        if not user_id:
            api_key_raw = request.headers.get("X-API-Key", "")
            if api_key_raw:
                from packages.core.auth.jwt_service import resolve_user_from_api_key
                from core.database import SessionLocal as _SL2
                _db2 = _SL2()
                try:
                    _u = resolve_user_from_api_key(_db2, api_key_raw.strip())
                    if _u:
                        user_id = _u.id
                finally:
                    _db2.close()

        # 3. Session cookie (existing flow)
        if not user_id:
            token = request.cookies.get(SESSION_COOKIE)
            if token:
                from core.auth import get_session_user_id
                user_id = get_session_user_id(token)

        if not user_id:
            if path.startswith("/api/"):
                from fastapi.responses import JSONResponse as _JR
                return _JR({"error": {"code": "unauthenticated", "message": "Authentication required"}}, status_code=401)
            return RedirectResponse(url="/login", status_code=303)

        # Resolve the user once: language (i18n) and the central project route guard.
        from core.database import SessionLocal as _SL
        from core.auth import get_user_by_id as _gubi, menu_state as _menu, project_route_guard as _guard
        _lang, _denied = "en", None
        _dbs = _SL()
        try:
            _user = _gubi(_dbs, user_id)
            _lang = getattr(_user, "language", None) or "en"
            if _lang not in ("en", "fr", "nl", "de", "it", "pt", "es"):
                _lang = "en"
            from core.auth import password_change_required as _pcr
            if _pcr(_user, path):
                _denied = (303, "/profile?must_change=1") if request.method == "GET" and not path.startswith("/api/") \
                    else (403, "Change your password before using STRADA")
            else:
                _denied = _guard(_dbs, _user, request.method, path)
                _menu(_dbs, _user, request)                    # one menu, one role label per project
        except Exception as _e:
            logging.getLogger("strada.auth").exception("auth middleware: user resolution failed: %s", _e)
            _denied = (500, "Authorisation check failed") if "/projects/" in path else None
        finally:
            _dbs.close()
        if _denied:
            _code, _msg = _denied
            if _code == 303:
                return RedirectResponse(url=_msg, status_code=303)
            if path.startswith("/api/") or request.headers.get("X-Requested-With") == "XMLHttpRequest":
                from fastapi.responses import JSONResponse as _JR
                return _JR({"error": {"code": "forbidden", "message": _msg}}, status_code=_code)
            from fastapi.responses import HTMLResponse as _HR
            return _HR(_msg, status_code=_code)
        request.state.lang = _lang
        # NOTE: we deliberately do NOT call install_on_environment() here
        # anymore. It used to mutate the single shared Jinja Environment's
        # globals with this request's language — but that Environment is
        # shared across all concurrent requests in this async app, so a
        # second request landing here (even on a single worker, since this
        # is `await`-ed) could overwrite the language mid-render and leave
        # a page showing a mix of two users' languages. Translation is now
        # injected per-request via i18n_context_processor() in
        # _configure_templates(), which is race-safe because it returns
        # into that single render's own context rather than shared state.

        return await call_next(request)

    # ── CSRF middleware (P0 — m041 hardening) ────────────────────────────────
    # Double-submit cookie pattern:
    #   POST/PUT/PATCH/DELETE must carry csrf_token cookie + X-CSRF-Token header
    #   (or _csrf_token form field). XHR calls and login are exempt.
    CSRF_SAFE_METHODS  = {"GET", "HEAD", "OPTIONS", "TRACE"}
    CSRF_EXEMPT_PATHS  = {"/login", "/health"}
    CSRF_COOKIE_NAME   = "csrf_token"
    CSRF_HEADER_NAME   = "x-csrf-token"
    CSRF_FORM_FIELD    = "_csrf_token"
    _csrf_log = logging.getLogger("strada.csrf")

    @app.middleware("http")
    async def csrf_middleware(request: Request, call_next):
        path    = request.url.path
        _secure = os.environ.get("STRADA_INSECURE_COOKIES", "").lower() not in ("1", "true")

        cookie_in = request.cookies.get(CSRF_COOKIE_NAME, "")
        token     = cookie_in or _secrets.token_hex(32)
        request.state.csrf_token = token

        # Safe methods: pass through, emit cookie
        if request.method in CSRF_SAFE_METHODS or path in CSRF_EXEMPT_PATHS:
            response = await call_next(request)
            response.set_cookie(CSRF_COOKIE_NAME, token, httponly=False,
                                samesite="strict", secure=_secure, path="/")
            return response

        # XHR API calls: exempt
        if request.headers.get("x-requested-with") == "XMLHttpRequest":
            return await call_next(request)

        # Validate CSRF token
        cookie_token = request.cookies.get(CSRF_COOKIE_NAME, "")
        header_token = request.headers.get(CSRF_HEADER_NAME, "")

        if not header_token:
            content_type = request.headers.get("content-type", "")
            if "multipart/form-data" in content_type:
                try:
                    from core.object_scope import FORM_MAX_FIELDS
                    await request.body()      # kept for the route: a form read from the stream reaches it empty
                    form = await request.form(max_fields=FORM_MAX_FIELDS)
                    header_token = form.get(CSRF_FORM_FIELD, "")
                except Exception as _e:
                    _csrf_log.debug("CSRF multipart read failed: %s", _e)
            else:
                try:
                    from urllib.parse import parse_qs as _parse_qs
                    body_bytes   = await request.body()
                    parsed       = _parse_qs(body_bytes.decode("utf-8", errors="ignore"))
                    header_token = parsed.get(CSRF_FORM_FIELD, [""])[0]
                except Exception as _e:
                    _csrf_log.debug("CSRF urlencoded read failed: %s", _e)

        if not cookie_token or not header_token or not _secrets.compare_digest(cookie_token, header_token):
            from fastapi.responses import JSONResponse as _JSONResponse
            return _JSONResponse(
                {"error": {"code": "CSRF_VALIDATION_FAILED", "message": "CSRF token mismatch"}},
                status_code=403,
            )

        response = await call_next(request)
        response.set_cookie(CSRF_COOKIE_NAME, cookie_token, httponly=False,
                            samesite="strict", secure=_secure, path="/")
        return response


def _register_routers(app: FastAPI) -> None:
    """Register all route routers (legacy monolith + modular API v1)."""

    # ── Legacy HTML + mixed routes ────────────────────────────────────────────
    app.include_router(auth_router)
    app.include_router(api_usage_router)
    app.include_router(rag_index_router)
    app.include_router(llm_tuning_router)
    app.include_router(analyst_router)          # analyst journey: value ledger, evidence map, run closure
    app.include_router(semantic_router)         # semantic engineer journey: vocabulary work, calibration, lexicon
    app.include_router(projects_router)
    app.include_router(projects_api_router)      # /api/v1/projects/{id}/... JSON endpoints of the project package
    from packages.task_manager.api.tasks_v1 import router as tasks_admin_router
    app.include_router(tasks_admin_router)       # /api/v1/admin/tasks — task panel (list, detail, kill, poll)
    app.include_router(nodes_router)
    app.include_router(capability_roadmap_router)
    app.include_router(reference_proposals_router)
    app.include_router(critical_path_router)
    app.include_router(taxonomy_router)
    app.include_router(matrix_router)
    app.include_router(matrix_batch_router)
    app.include_router(import_router)
    app.include_router(documents_router)
    app.include_router(analysis_router)
    app.include_router(signal_router)
    app.include_router(corpus_router)
    app.include_router(whatif_router)          # F-04 — What-If simulation mode
    app.include_router(structure_router)       # F-07 — partial structure (dummy CC / BP)
    app.include_router(readiness_router)       # F-06 — DC readiness and accepted risk
    app.include_router(diagnosis_router)       # X-2 / X-3 — expert diagnosis
    app.include_router(metadata_router)
    app.include_router(doc_types_router)
    app.include_router(lexicon_router)
    app.include_router(glossary_router)
    app.include_router(dc_matrix_router,       prefix="/projects")
    app.include_router(org_units_router,        prefix="/projects")
    app.include_router(continuity_pages_router, prefix="/projects")   # Doctrine continuity — HTML page
    app.include_router(decision_workbench_router)                       # DOM-DL action library, evaluation, commitment
    app.include_router(decision_pages_router,   prefix="/projects")   # DOM-DL WP3 — HTML pages
    app.include_router(training_router)                                # TRAINING-01 — persona guides

    # Sprint 2 — Ticket ingestion
    from api.routes.ticket_ingestion import router as ticket_router
    app.include_router(ticket_router)
    app.include_router(decisions_router,        prefix="/api/v1/projects")  # DOM-DL WP2 — JSON API
    app.include_router(continuity_router,       prefix="/api/v1/projects")  # Doctrine continuity — JSON API
    app.include_router(email_ingestion_system_api)
    app.include_router(email_ingestion_project_api)
    app.include_router(email_ingestion_web)

    # ── Modular API v1 (runs alongside monolith during migration) ─────────────
    app.include_router(glossary_api_v1)
    app.include_router(skos_mappings_api_v1)
    app.include_router(projects_api_v1)
    app.include_router(matrices_api_v1)
    app.include_router(settings_api_v1)
    app.include_router(documents_api_v1)
    app.include_router(signal_quality_api)
    app.include_router(onboarding_router)       # R-UX-5: demo project seeding
    app.include_router(document_types_api_v1)
    app.include_router(import_api_v1)
    app.include_router(taxonomy_api_v1)
    app.include_router(dc_dashboard_api_v1)
    app.include_router(tensions_api_v1)
    app.include_router(scopes_api_v1)
    app.include_router(excom_api_v1)
    app.include_router(excom_summary_router)      # FR-02-02: executive summary API
    app.include_router(stakeholders_api_v1)
    app.include_router(stakeholders_pkg_api_v1)
    app.include_router(collection_runs_api_v1)
    app.include_router(annotations_api_v1)    # v0.38 — work annotations
    app.include_router(tif_api_v1)


def _register_exception_handlers(app: FastAPI) -> None:
    """Register 422 validation error and 500 unhandled exception handlers."""
    import logging as _logging
    from fastapi import Request as _Req
    from fastapi.responses import JSONResponse as _JSONResponse
    import json
    from fastapi.exceptions import RequestValidationError as _RVE

    _err_log = _logging.getLogger("strada.errors")

    @app.exception_handler(_RVE)
    async def validation_error_handler(request: _Req, exc: _RVE):
        """Return structured 422 with field-level details instead of FastAPI default."""
        from fastapi.encoders import jsonable_encoder
        details = jsonable_encoder(exc.errors(), custom_encoder={bytes: lambda b: b.decode("utf-8", "replace"),
                                                                 Exception: str})
        _err_log.warning("Validation error on %s: %s", request.url.path, details)
        return _JSONResponse(
            {"error": {"code": "VALIDATION_ERROR", "message": "Request validation failed",
                       "details": details}},
            status_code=422,
        )

    @app.exception_handler(json.JSONDecodeError)
    async def body_not_json_handler(request: _Req, exc: json.JSONDecodeError):
        """A body that is not JSON is the caller's mistake (400); any other unreadable JSON stays a server error."""
        import traceback
        frames = traceback.extract_tb(exc.__traceback__)
        if any(f.name == "json" and "starlette" in f.filename for f in frames):
            return _JSONResponse({"error": {"code": "INVALID_JSON", "message": "The request body is not valid JSON"}},
                                 status_code=400)
        return await unhandled_error_handler(request, exc)

    @app.exception_handler(Exception)
    async def unhandled_error_handler(request: _Req, exc: Exception):
        """Log and return a safe 500 — never expose stack traces."""
        _err_log.exception("Unhandled error on %s", request.url.path)
        return _JSONResponse(
            {"error": {"code": "INTERNAL_ERROR", "message": "An unexpected error occurred"}},
            status_code=500,
        )


def _register_utility_routes(app: FastAPI) -> None:
    """Register /health, /api/v1/status, and the / home redirect."""
    import time as _time
    from fastapi.responses import JSONResponse as _JSONResponse

    _app_start = _time.time()

    @app.get("/health", include_in_schema=False)
    def health():
        """Lightweight liveness probe — no DB required."""
        return _JSONResponse({"status": "ok", "version": STRADA_VERSION})

    @app.get("/source", include_in_schema=False)
    def source_code():
        """AGPL-3.0 §13: the source of this installation (STRADA_SOURCE_URL when published elsewhere)."""
        from fastapi.responses import RedirectResponse as _RR, Response as _Resp
        url = os.environ.get("STRADA_SOURCE_URL", "").strip()
        if url.startswith(("https://", "http://")):
            return _RR(url, status_code=302)
        from core import source_archive
        return _Resp(source_archive.build(STRADA_VERSION), media_type="application/zip",
                     headers={"Content-Disposition": f'attachment; filename="strada-{STRADA_VERSION.replace(" ", "-")}-source.zip"'})

    @app.get("/api/v1/status")
    def api_status():
        """Readiness probe — checks DB connectivity and returns runtime info."""
        db = SessionLocal()
        try:
            db.execute(__import__("sqlalchemy").text("SELECT 1"))
            db_ok = True
        except Exception as _e:
            logging.getLogger("strada.health").debug("health DB check failed: %s", _e)
            db_ok = False
        finally:
            db.close()

        return _JSONResponse({
            "status": "ok" if db_ok else "degraded",
            "version": STRADA_VERSION,
            "uptime_seconds": round(_time.time() - _app_start),
            "database": "ok" if db_ok else "error",
        }, status_code=200 if db_ok else 503)

    @app.get("/", response_class=HTMLResponse)
    def home(request: Request):
        from fastapi.responses import RedirectResponse as _RR
        db = SessionLocal()
        try:
            user = get_current_user(request, db)
            if not user:
                return _RR("/login", status_code=302)

            # Admin → Admin Dashboard
            if user.role == "admin":
                return _RR("/workspace", status_code=302)

            # Other roles: look up projects and assigned DCs
            from core.models import ProjectMember, DOMActivation
            memberships = db.query(ProjectMember).filter(
                ProjectMember.user_id == user.id
            ).all()

            if not memberships:
                return _RR("/projects/", status_code=302)

            # Single project + assigned DCs → My Workspace direct
            if len(memberships) == 1:
                pid = memberships[0].project_id
                has_dc = db.query(DOMActivation).filter(
                    DOMActivation.project_id == pid,
                    DOMActivation.assigned_to == user.id,
                    DOMActivation.active == True,
                ).first()
                if has_dc:
                    return _RR(f"/projects/{pid}/my-workspace", status_code=302)
                return _RR(f"/projects/{pid}", status_code=302)

            # Multiple projects → project list
            return _RR("/projects/", status_code=302)
        finally:
            db.close()


# ── Public factory ────────────────────────────────────────────────────────────

def create_app() -> FastAPI:
    """
    Assemble and return the STRADA FastAPI application.

    Delegates each concern to a focused private function:
      _configure_templates       — Jinja2, i18n, custom filters
      _run_startup_tasks         — DB init, migrations, bootstrap, OWL, lexicon
      _start_background_services — API usage counter, embeddings, task runner, schedulers
      _register_middlewares      — security headers, auth, CSRF
      _register_routers          — all include_router calls
      _register_exception_handlers — 422 / 500 handlers
      _register_utility_routes   — /health, /api/v1/status, /
    """
    from packages.core.logging.setup import configure_logging
    configure_logging()

    # object_scope_guard: every object id of a /projects/{id}/ URL must belong to that project
    # (cross-project access found by the ISO 25010 audit of 28 Nov 2026).
    from fastapi import Depends as _Depends
    from core.object_scope import object_scope_guard
    app = FastAPI(title="STRADA-DOM", version=STRADA_VERSION,
                  dependencies=[_Depends(object_scope_guard)])

    _configure_templates(app)
    _run_startup_tasks()
    _start_background_services()
    _register_middlewares(app)
    # Compress large pages (a scored matrix is several megabytes of HTML). Server-sent event streams
    # are left alone by the middleware.
    from starlette.middleware.gzip import GZipMiddleware
    app.add_middleware(GZipMiddleware, minimum_size=2048)
    _register_routers(app)
    _register_exception_handlers(app)
    _register_utility_routes(app)

    return app


app = create_app()

# Export templates for use in routes
templates = app.state.templates
