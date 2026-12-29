# STRADA — Strategic Trajectory and Risk Arbitration for Data Assets

> Version 1.00 RC1 (Release Candidate 1) | Data Operating Model (DOM) Framework by Pascal Laveaux
>
> **Installing from scratch?** Read [INSTALL.md](INSTALL.md): requirements, platform and architecture choices.

## What is STRADA

STRADA is a decision-support platform for data leadership. It gives CDOs, data teams, and executive committees a shared, structured view of how an organisation manages its data — what is working, what is at risk, and what governance decisions need to be made.

STRADA connects corporate strategy to data operations through a traceable chain of five levels (Business Targets → Critical Capabilities → Business Processes → Data Capabilities → Realizations), four scoring matrices, an AI-assisted signal detection pipeline, a full DOM-DL governance engine for structured decision-making, and a Human-in-the-Loop annotation layer that enriches every LLM inference with human-verified expert knowledge.

## Key Features

- **5-Level Strategy Chain** — BT → CC → BP → DC → RE with 4 scoring matrices (IMP, ICT×2, IDF)
- **AI Signal Detection** — extract Signals from corporate documents via configurable LLM backend (Anthropic / Ollama / Mock)
- **Strong / Weak Signal distinction** — declarative (apply now / defer) vs inferential assertion types
- **DOM-DL Governance Engine** — from a signal to a signed decision: triage by level, causal tree, library of actions, options, evaluation on assessed or derived criteria (never an invented value), signature by the right authority, dated consequences, drift, reviews
- **Annotation-Driven LLM Enrichment** — opt-in human annotation layer with role taxonomy (context / rationale / constraint / validation), temporal decay weighting, inline markers (⚡ Critical / ⊘ Exclude), and automatic injection into all AI inference pipelines
- **Threaded Annotations** — centered RTF modal (Note / Question / Message), @mention autocomplete, reply threads, resolve/reopen, per-project marker colour customisation
- **5 User Roles** — STRADA Admin, Project Admin, Analyst, Semantic Engineer, Reader
- **Semantic Engineer role** — dedicated vocabulary layer owner: glossary SKOS, inter-mappings, signal quality dashboard, scoring threshold calibration
- **Quality Metrics Dashboard** — signal detection precision/recall, golden dataset, RAG retrieval quality, backend equivalence, longitudinal governance KPIs
- **TIF — Temporal Intelligence Framework** — EWMA analytics, chain-of-thought projection agent, silent drift detection, signal revision history
- **SDRI — Strategic Data Risk Index** — motivation-weighted composite score, Spotlight, inter-period history
- **DOM Taxonomy** — 4 macro-processes (GOVERN / MANAGE / BUILD / RUN), 14 L2 capabilities, 84 L3 sub-capabilities, OWL v2.3.4
- **Data Citizenship Matrix** — RACI stakeholder × DC responsibility matrix
- **Organisation Units** — hierarchical org tree with DC accountability links and AI discovery
- **RE Ingestion** — staged Realization import with AI qualification, dispatch rules, analyst review
- **Continuous Intake** — e-mails and tickets read every night, each signal sent to the holder of its capability
- **Readiness, Diagnosis, What-If** — is a capability ready for what relies on it, in which order to build, what a scenario changes
- **Native Capabilities** — the organisation's own capabilities, assessed one by one beside their DOM anchor
- **Replay** — read a run again with another model or context and compare
- **Proposals to the DOM model** — raised by semantic engineers with their evidence, decided by the author
- **Email Ingestion** — one IMAP mailbox, Gmail and Outlook included (their OAuth sign-in and the inbound webhook are not available)
- **Business Glossary** — 12 SKOS relation types, OWL/RDF import, SKOS inter-mappings with discount_factor
- **ExCom Dashboard** — 7-tab executive view (Alignment / Roadmap / Budget / Tensions / Evolution / Strong Signals / Realizations), PDF/PPTX export, LLM-generated narrative
- **Cadenced Reviews** — periodic ExCom Decision Pack with portfolio snapshot and AI narrative
- **Multi-Analyst Collaboration** — DC assignment, scoped permissions, notifications, My Workspace, Admin Workspace
- **RAG Pipeline** — ChromaDB (→ pgvector → TF-IDF → keyword fallback), DC-DC NetworkX subgraph, active tensions injection
- **Process-based Task Manager** — all AI jobs run as OS processes with live TaskPanel, instant kill, interrupt-on-restart
- **i18n** — EN / FR / DE / ES / IT / NL / PT, per-request language switching. Source language: English.
- **In-App Training** — five guided walkthroughs, one per role, open to any signed-in user

## Technical Profile

| Metric | Value |
|---|---|
| Python modules (application) | 440 |
| Jinja2 templates | 142 |
| DB migrations | 129 (idempotent, applied at start-up) |
| Automated tests | 210 test files, about 2,500 tests |
| Supported locales | EN / FR / DE / ES / IT / NL / PT |
| DOM taxonomy | 4 macro-processes, 14 L2 capabilities, 84 L3 sub-capabilities (OWL v2.3.4) |

## Quick Start

### Prerequisites

- Python 3.11+
- `data/dom-v2_1-complete.owl` — DOM taxonomy file (required)
- LLM API key — required only for AI features (Anthropic backend; Ollama runs offline and needs none)

### Windows

```bat
:: First-time setup
setup_env.bat

:: Start the server
start.bat
```

### Linux / macOS

```bash
./setup_env.sh
./start.sh
```

### Docker

```bash
docker compose up
```

Open **http://localhost:8000** — default login: `admin / strada2026`

> Change `STRADA_ADMIN_PASSWORD` before any shared deployment.

## Environment Variables

| Variable | Default | Description |
|---|---|---|
| `STRADA_ADMIN_PASSWORD` | `strada2026` | Admin password on first boot |
| `STRADA_INSECURE_COOKIES` | *(unset)* | Set `1` for HTTP local dev (disables secure cookie) |
| `STRADA_SESSION_IDLE_MINUTES` | `30` | A session unused for this long expires (5 – 1440) |
| `STRADA_SESSION_MAX_HOURS` | `12` | Absolute lifetime of a session after login (1 – 720) |
| `STRADA_KEEP_SESSIONS_ON_RESTART` | *(unset)* | By default every session ends when the server starts; set `1` to keep the unexpired ones |
| `STRADA_DB_URL` | SQLite file | SQLAlchemy URL — override for PostgreSQL |
| `STRADA_DB_ECHO` | *(unset)* | Set `1` to log all SQL statements |
| `STRADA_HOST` | `127.0.0.1` | Bind address (set `0.0.0.0` for Docker) |
| `STRADA_PORT` | `8000` | Bind port |
| `STRADA_LOG_DIR` | `logs/` | Directory for rotating log files |
| `ANTHROPIC_API_KEY` | *(unset)* | API key for Anthropic backend |
| `STRADA_LLM_BACKEND` | *(unset)* | LLM backend: `anthropic` / `ollama` / `mock`; overrides the choice made in Settings → LLM Backend. With no choice, or an unknown name, STRADA makes no AI call |
| `STRADA_ANTHROPIC_MODEL` | *(unset)* | Anthropic model; overrides the choice made in Settings → LLM Backend (`claude-sonnet-5-6` by default) |
| `STRADA_OLLAMA_URL` | `localhost:11434` | Ollama server URL |
| `STRADA_OLLAMA_MODEL` | `mistral` | Ollama model name (Settings → LLM overrides it; a 3–4 B instruct model such as `qwen3:4b-instruct-2507-q4_K_M` suits a 4 GB GPU) |
| `STRADA_DUMP_PROMPTS` | *(unset)* | Diagnostics: write the first *n* Ollama exchanges to `logs/prompts/` (they contain corpus text) |
| `STRADA_NO_MONITOR` | *(unset)* | `start.bat`: set `1` not to open the AI activity monitor |
| `STRADA_SOURCE_URL` | *(unset)* | Where the footer link *Source code (AGPL-3.0)* points; unset, `/source` sends the code of the running installation as a zip |
| `STRADA_BASE_URL` | `http://localhost:8000` | Address of the installation in the links of the e-mails (the setting `digest_base_url` overrides it) |
| `STRADA_DATA_KEY` | `db/.strada_data_key` | Key that encrypts the stored credentials. **Back the file up with the database**: without it, passwords and tokens must be typed again |
| `STRADA_JWT_SECRET` | `db/.strada_jwt_secret` | Secret of the API tokens |
| `STRADA_TRUST_PROXY` | *(unset)* | Set `1` behind a reverse proxy: the client address is read from its headers |
| `STRADA_FLUX_HOUR` | `2` | Local hour of the nightly run of the continuous intake |
| `STRADA_NER_BACKEND` | `auto` | Name recognition: `auto` / `off` / a named backend |
| `STRADA_DISABLE_SCHEDULERS` | *(unset)* | Set `1` to start without any background scheduler |
| `TICKET_POLL_INTERVAL_HOURS` | *(see `ticket_ingestion/services/scheduler.py`)* | Interval of the ticket connectors |
| `DRIFT_SCHEDULER_INTERVAL_HOURS` | `24` | Drift monitoring sweep interval |
| `ANN_REINDEX_INTERVAL_HOURS` | `24` | Annotation llm_weight reindex interval |

## Large imports (thousands of files, e-mail archives)

Library → **Triage in the background** (ticked by default) or **Import the archive** (.zip, sub-folders included).
Files are stored at once; a pool of workers on the server extracts, segments and classifies them, and the progress
bar shows what is left. A server restart resumes the queue.

| Variable / setting | Default | Effect |
|---|---|---|
| `STRADA_INGEST_WORKERS` / `ingestion.workers` | 2 with Ollama, 6 with the cloud API (max: cores − 2) | Background triage workers |
| `ingestion.mail_ignore_senders` | — | Comma-separated sender fragments whose e-mails are kept but not analysed (e.g. `restauration@, cse@, servicenow@`) |
| `ingestion.mail_ignore_subjects` | — | Comma-separated subject prefixes treated the same way |

What saves AI calls on a mailbox:

- an e-mail's title, date and author come from its headers (no classification call);
- automatic messages (auto-replies, calendar answers, no-reply senders, the lists above) are set aside;
- the quoted history of a reply is set aside when the message it answers is in the corpus (e-mails are triaged
  in sending order, and a reply imported before its original is caught up when the original arrives);
- the DOM metadata of passages is classified ten passages per call across documents.

Measured on the 5,434 e-mails of the Petronor UAT corpus: 10,652 AI calls at import before, about 520 after
(460 with the ignore lists set); 6,819 passages to analyse in a corpus run before, 5,231 after (4,562 with the
lists) — and fewer still once the metadata pass has marked the passages without any relevance.

**Local model on a 4 GB GPU (e.g. Quadro P2000).** Run Ollama with `OLLAMA_NUM_PARALLEL=1`,
`OLLAMA_MAX_LOADED_MODELS=1`, `OLLAMA_FLASH_ATTENTION=1`, `OLLAMA_KV_CACHE_TYPE=q8_0` and a long
`OLLAMA_KEEP_ALIVE` (e.g. `24h`) so the model is never reloaded between files; use a model that fits entirely in
VRAM (3–4 B parameters, Q4) and keep `STRADA_INGEST_WORKERS=2`: one request on the GPU, the other worker extracting
and segmenting the next file on the CPU. Settings → Local AI tuning shows what fits and measures real throughput.

## User Roles

| Role | Scope | Capabilities |
|---|---|---|
| STRADA Admin | Global | All projects, all users, settings, LLM config, VOCAB editor |
| Project Admin | Project | Members, holders of the capabilities, project settings, Admin Workspace |
| Analyst | Project | Scoring, signals, DC updates, corpus runs, My Workspace |
| Semantic Engineer | Project | Glossary, mappings, anchors of the signals, thresholds, proposals to the DOM model |
| Reader | Project | Read-only; lands on the ExCom view and exports it |

A **CDO** is a designation, not a role: a project may have several. A CDO signs the decisions of level 2 and above, authorises
the AI policy and publishes the reviews.

## Training

In-app training guides (sign in first):

- `/training/` — hub
- `/training/admin-strada` — STRADA Admin walkthrough
- `/training/admin-projet` — Project Admin walkthrough
- `/training/analyst` — Analyst walkthrough
- `/training/semantic-engineer` — Semantic Engineer walkthrough
- `/training/reader` — Reader walkthrough

Training seed: `python seeds/training_seed.py [--reset]`

## Utility Scripts

See [scripts/README.md](scripts/README.md) for the full list. The ones used most:

| Script | Description |
|---|---|
| `scripts/reset_admin.py` | Reset the admin password / create an admin account |
| `scripts/repair_db.py` | SQLite integrity check and dump/restore repair |
| `scripts/recover_wal.py` | Aggressive WAL recovery (4 progressive techniques) |
| `scripts/find_db.py` | Locate the live database file |
| `scripts/download_ner_models.py` | Install the optional local NER models (GLiNER, spaCy) |
| `scripts/dependency_audit.py` | Check pinned dependencies against vulnerability databases (release gate) |
| `scripts/sqlite_to_postgres.py` | Move an existing SQLite database to PostgreSQL |
| `tools/ai_monitor/ai_monitor.pyw` | Small always-on-top window: CPU / RAM / GPU / VRAM, Ollama model, tokens and speed (Windows) |
| `tools/ollama_signal_probe.py` | Check that the local model detects signals in a known passage |

## Architecture

**Stack**: Python 3.11+ · FastAPI · Starlette · SQLAlchemy 2 · SQLite WAL (PostgreSQL-ready) · Jinja2 · Uvicorn
**Security**: Argon2id · session cookies · CSRF double-submit · CSP + 5 HTTP security headers · rate-limited login
**AI**: Configurable LLM backend (Anthropic / Ollama / Mock) · ChromaDB / pgvector RAG · NetworkX DC-DC graph · Human-in-the-Loop annotation enrichment layer

```
strada/
├── api/              # FastAPI app + routes (HTML pages and JSON API)
├── core/             # ORM models, AI pipeline (core/pipeline), auth, taxonomy loader
├── packages/         # Modular services — decisions, documents, tif, excom, glossary, … (each with tests/)
├── web/              # Jinja2 templates, CSS design tokens, JS
├── data/             # dom-v2_1-complete.owl, DOM sections JSON, anchor_keywords.yaml, lexicon
├── migrations/       # numbered idempotent DB migrations (run at start-up)
├── locales/          # EN/FR/DE/ES/IT/NL/PT gettext catalogues
├── seeds/            # training_seed.py
├── scripts/          # maintenance and migration scripts (see scripts/README.md)
├── tools/            # AI activity monitor, Ollama probe
├── LLM_ModelFiles/   # Ollama Modelfile for the local model
├── tests/            # cross-cutting tests (ratchets, migrations, templates)
├── Guides/           # user documentation and the two DOM books (PDF; the books are all rights reserved)
└── IA Markdowns/     # architecture, notes per area, code map, CHANGELOG, backlog
                      # start with CONTEXT-INDEX.md
```

## Guides

- [User Guide](Guides/STRADA_User_Guide_v100RC1.pdf): learn STRADA step by step.
- [Implementation Cookbook](Guides/STRADA_Cookbook_v100RC1.pdf): from first deployment to operational governance.
- [Feature List](Guides/STRADA_Feature_List_v100RC1.pdf): the inventory of implemented features.
- [Algorithmics Reference](Guides/STRADA_Algorithmics_Reference_v100RC1.pdf): the DOM-DL reasoning, its terms, logic and formulas.
- [LLM Calibration Guide](Guides/STRADA_LLM_Calibration_Guide_v100RC1.pdf): the calibration method and the PROBE benchmark.

## The DOM Framework

STRADA implements the **Data Operating Model (DOM)** — a strategic governance methodology authored by Pascal Laveaux. The DOM provides a structured framework for CDOs to align data strategy with business objectives through a five-level capability chain, four assessment dimensions (Process / People / System / Data), and a full decision lifecycle (DOM-DL).

Two books describe the framework:

- [The Data Operating Model](Guides/DOM_Main_Book.pdf): the model, its reasoning and its use.
- [Reference Volume](Guides/DOM_Reference_Volume.pdf): the full specification of the 4 macro-processes, 14 capabilities and 84 sub-capabilities.

Both books are © 2026 Pascal Laveaux, **all rights reserved**. They are not covered by the AGPL: you may read them here, but not redistribute or adapt them without the author's written permission.

## Contributing

STRADA is open source under the GNU AGPL-3.0 license. Contributions are welcome — please open an issue before submitting a pull request.

## License

Copyright © 2024–2026 Pascal Laveaux.

STRADA is free software: you can redistribute it and/or modify it under the terms of the GNU Affero General Public License as published by the Free Software Foundation, version 3.

The two DOM books in `Guides/` (`DOM_Main_Book.pdf`, `DOM_Reference_Volume.pdf`) are excluded from this license: all rights reserved.

See [LICENSE](LICENSE) for the full license text.
