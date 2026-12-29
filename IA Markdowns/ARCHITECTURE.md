# STRADA — Architecture Reference

> Version 1.00 RC1 · 26 December 2026. For the exact list of tables, services and routes, read `CODE-MAP.md`
> (generated from the source). For one functional area, start from `CONTEXT-INDEX.md`.

## 1. What STRADA is

STRADA (Strategic Trajectory and Risk Arbitration for Data Assets) implements DOM-DL, the Decision Layer of the
Data Operating Model (DOM) by Pascal Laveaux. It scores the chain **Business Target → Critical Capability →
Business Process → Data Capability → Realization** through four matrices (IMP, ICT, ICT, IDF), reads documents to
find signals on the capabilities, and carries what matters to a decision that a person signs.

Three rules shape the whole design:

- **The Data Capability is the pivot.** Every signal, tension, decision and risk is keyed to a node of the DOM
  taxonomy (`dc_anchor_id`), never to the organisation's own wording. The organisation's names live beside it, as
  mappings and native capabilities (`dc_natives`).
- **The AI proposes, a person decides.** No level, anchor, option or decision becomes effective without someone.
- **The organisation's documents stay where the administrator decided.** One dispatcher chooses the AI backend.

## 2. Repository

```
strada/
├── api/main.py           create_app(): templates, start-up tasks, background services, middlewares, routers
├── api/routes/           HTML pages and page-level JSON; decisions/ and projects_pkg/ are packages of routes
├── core/                 ORM models, authentication, AI pipeline (core/pipeline), taxonomy loader, i18n, CSP
├── packages/             functional modules, each with services/, often api/ (JSON) and tests/
├── web/templates, static Jinja2 pages, one stylesheet (static/css/style.css), a few scripts, local vendor files
├── migrations/           132 numbered idempotent migrations (m001 → m133; m064 is not used)
├── data/                 DOM taxonomy (OWL v2.3.4), DOM sections, anchor keywords, lexicon
├── locales/              gettext catalogues: en, fr, de, es, it, nl, pt
├── scripts/, tools/      maintenance, PostgreSQL move, quality gates, AI monitor, benches
├── tests/                cross-cutting tests: ratchets, migrations, templates, routing, documentation
├── Guides/               user documentation (PDF), the source of the User Guide, the DOM books
└── IA Markdowns/         this documentation
```

Modules: `collection_runs`, `continuity`, `core`, `dc_dashboard`, `decisions`, `diagnosis`, `documents`,
`email_ingestion`, `excom`, `glossary`, `import_wizard`, `maintenance`, `matrices`, `notifications`, `org_units`,
`projects`, `readiness`, `settings`, `stakeholders`, `task_manager`, `taxonomy`, `ticket_ingestion`, `tif`, `whatif`
(`integration` holds cross-module tests).

## 3. A request

1. **Security headers** — `core/csp.py` draws a nonce per response. Scripts carry it; inline event handlers are
   refused by the browser, pages use `data-on-<event>` attributes bound by `web/static/js/actions.js`.
2. **Authentication** — session cookie `strada_session` (or an API key / token for the JSON API). No session: 401 for
   `/api/…`, redirect to the login page otherwise. Public paths: `/login`, `/static`, `/health`, `/api/v1/status`.
3. **Authorisation** — `core.auth.project_route_guard` checks every path that names a project before the route runs:
   no role on the project → 403; reading → any member; writing → admin or analyst; vocabulary, calibration and
   alignment → also the semantic engineer; signing a decision, the AI policy and the reviews → also a designated CDO.
   `core/object_scope.py` then checks that every object id in the path belongs to that project.
4. **CSRF** — double-submit cookie on every form; `apiFetch()` sends `X-Requested-With` for the JSON calls.
5. **Route → service → `db.commit()`** — routes hold no business rule; services take a session and return data.

## 4. Data

SQLite in WAL mode by default (`db/strada.db`), PostgreSQL through `STRADA_DB_URL`. `migrations/runner.py` applies
what is missing at every start. SQLite accepts one writer at a time: **never call a language model while a write
transaction is open** (`core/write_lock_guard.py` reports it). A migration checks before it alters
(`migrations/_dialect.py` gives helpers that work on both databases).

Credentials stored in the database (mailbox password, API keys of connectors) are encrypted with the key of
`db/.strada_data_key` (`core/crypto_store.py`).

## 5. AI

- `core/pipeline/_anthropic.py::llm_call()` is the only way out to a model. `_get_backend_config()` reads the active
  backend: `anthropic`, `ollama` or `mock`. With Ollama, nothing reaches an external API.
- The Anthropic model is a setting (`llm.anthropic_model`, default `claude-sonnet-5-6`; `STRADA_ANTHROPIC_MODEL`
  overrides it). A project is pinned to the model of its first run (`model_pin_service`); changing it needs a reason.
- A corpus run reads the passages in the order the documents were written. The prompt receives the neighbouring
  capabilities, open tensions, the closest glossary terms and capabilities (RAG), the vocabulary mappings and the
  annotations that analysts opened to the AI. A signal whose excerpt is not found in its passage is dropped.
- After the run, the anchor check compares each signal with the specification sections of the DOM capabilities and
  flags doubtful anchors; it moves nothing.
- Each run stores its manifest and context: it can be resumed, replayed and compared.

Details: `CONTEXT-03-corpus-signaux.md`, `CONTEXT-11-pipeline-ia-task-manager.md`, `CONTEXT-ai-architecture.md`.

## 6. Background work

| What | Where | When |
|---|---|---|
| Long AI jobs (matrix batch, corpus run, analysis run, signal re-run, single calls) | OS processes, `packages/task_manager` | on demand; stopped from the task panel, resumed after a restart |
| Triage of uploaded documents | thread pool, `ingestion_queue` | on upload |
| Mailbox polling | `email_ingestion/services/scheduler.py` | every `poll_schedule_minutes` |
| Continuous intake | `documents/services/flux_service.py` | once a night (`STRADA_FLUX_HOUR`), projects that enabled it |
| Drift and expired promises | `decisions/services/drift_scheduler.py` | every 24 h |
| Annotation weights | `decisions/services/annotation_reindex_scheduler.py` | every 24 h |
| E-mail digest, tickets | `notifications`, `ticket_ingestion` schedulers | per their settings |

`STRADA_DISABLE_SCHEDULERS=1` starts without them (the test suite does). One worker process serves the application:
the job stores and registries live in its memory.

## 7. Pages

Server-rendered Jinja2 with HTMX and small scripts; no build step, no script loaded from outside
(`tests/test_no_cdn_dependency.py`). Five themes. The project menu follows the work: *Strategy chain, Alignment,
Evidence, Assess, Anticipate, Decide*; what it shows depends on the role. Landing page: *My work* for an analyst,
*My vocabulary work* for a semantic engineer, ExCom for a reader.

## 8. Closed decisions

| ID | Decision |
|---|---|
| ARCH-01 | DC-DC relations are an in-memory NetworkX graph (`dc_graph_service.py`) rebuilt from validated rows; no RDF at runtime |
| ARCH-02 | Vector store: ChromaDB on file, behind `VectorBackend`; pgvector can replace it; TF-IDF and keywords as fallbacks |
| ARCH-03 | Several business units: one shared project or one per unit, at the implementer's choice |
| UI | The React application of 2025 was dropped for server-rendered pages (one developer, one front end) |
| Reference | Nobody edits the DOM taxonomy in STRADA: a semantic engineer proposes, the author decides in an OWL release |
| Out of scope | SSO / OIDC cancelled; multi-tenancy deferred without date (`tenant_id` columns of early versions stay at `default`) |

## 9. Quality gates

`python -m pytest -p no:cacheprovider` must stay green. Ratchets that only go down: function complexity
(`tests/complexity_baseline.txt`, ceiling 30), inline handlers, scripts from a CDN. `scripts/pre-commit` runs the
security checks before each commit. `tests/test_docs_current.py` fails when a living document names a file that no
longer exists or when `CODE-MAP.md` no longer matches the code.
