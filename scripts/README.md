# STRADA — utility scripts

Run every script from the STRADA folder, with the virtual environment active
(`.venv\Scripts\activate` on Windows, `source .venv/bin/activate` on Linux / macOS).
Scripts that write to the database say so: **stop STRADA first** and keep a copy of `db/strada.db`.

## Accounts and maintenance

| Script | What it does | Writes? |
|---|---|---|
| `reset_admin.py` | Reset the admin password, or create the admin account if it is missing | yes |
| `fix_stuck_runs.py` | Mark analysis runs left "running" by a crash as failed | yes (asks first) |
| `find_db.py` | Find the SQLite files under the STRADA folder and tell which one holds the data | no |
| `repair_db.py` | SQLite integrity check, then dump / restore into a clean file | yes |
| `clean_orphans.py` | Remove rows left without their parent by deletions made before 25 December 2026; detach the audit entries of deleted projects | yes |
| `recover_wal.py` | Recover a database whose WAL file is corrupted (4 techniques, least destructive first) | yes |

## DOM taxonomy and content

| Script | What it does | Writes? |
|---|---|---|
| `init_dom_definitions.py` | Fill the missing English definitions of DOM terms in the glossary from the OWL file | yes |
| `reload_dom_sections.py` | Rebuild the 15 content sections of every DOM capability from the OWL file and `data/dom_sections.json` | yes |
| `seed_roadmap_demo.py` | Create an illustrative roadmap project (critical path at UAT volume) | yes |
| `../seeds/training_seed.py` | Create or reset (`--reset`) the training project used by the in-app guides | yes |

## Moving to PostgreSQL

See `../POSTGRES_SETUP.md`. Two routes:

| Script | Route |
|---|---|
| `export_sqlite.py` → `import_to_pg.py` → `verify_migration.py` | Export to JSON, import into PostgreSQL, compare row counts |
| `sqlite_to_postgres.py` | Direct copy, table by table, after checking both databases are at the same migration level |
| `smoke/test_pgvector.py` | Check that pgvector works on the target database (`STRADA_DB_URL` must be set) |

## Local AI models

| Script | What it does |
|---|---|
| `download_ner_models.py` | Install the optional named-entity models (GLiNER, spaCy) used by the stakeholder discovery; run once online, then works offline |
| `../tools/ollama_signal_probe.py` | Check that the local Ollama model finds signals in a known passage, with and without STRADA's JSON constraint |
| `../tools/ai_monitor/ai_monitor.bat` | Small always-on-top window: CPU / RAM / GPU / VRAM, Ollama model and runtime, tokens, speed, alerts (Windows; started by `start.bat`) |
| `../LLM_ModelFiles/switch-to-qwen3-instruct.bat` | Download Qwen3 4B Instruct and (re)build the `qwen3-strada` Ollama model |

## Quality gates (development)

| Script | What it does |
|---|---|
| `pre-commit` | Git hook: security checks before each commit (`cp scripts/pre-commit .git/hooks/pre-commit`) |
| `pre_commit_ci.py` | The same checks for CI (`.github/workflows/ci.yml`) |
| `code_map.py` | Write `IA Markdowns/CODE-MAP.md` (tables, services, routes) from the source; `--check` tells whether it is up to date |
| `../tools/anchor_check_bench.py` | Measure the anchor check on a set of signals |
| `dependency_audit.py` | Check pinned dependencies against vulnerability databases (`--strict` for a release) |

## legacy/

One-off repairs for databases older than the current migrations (`fix_db.py`, `repair_m051.py`,
`upgrade_dom_v21.py`, `migrate_email_ingestion.sql`). The start-up migrations now do this work; keep them only for
very old databases.
