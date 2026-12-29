# Installing STRADA from scratch

STRADA 1.00 RC1 · December 2026

This guide takes you from an empty machine to a running STRADA. Read section 1 first: four choices
(AI backend, database, operating system, documents folder) decide everything else.

---

## 1. Choices to make before installing

### 1.1 Where does the AI run?

STRADA uses a language model to classify documents, detect signals and draft proposals. Every call
goes through one dispatcher, so the choice is made once, in **Settings → LLM** (or with
`STRADA_LLM_BACKEND`), and can be changed later. Until it is made, and whenever STRADA cannot read it or does not
know the name, no AI call is made: STRADA never picks an engine itself.

| | **Cloud — Anthropic API** | **Local — Ollama** | **None / Mock** |
|---|---|---|---|
| Where documents go | Sent to Anthropic over HTTPS | Never leave the machine | Nowhere |
| Quality | Best (large models) | Good with a 4 B instruct model; better with 8 B+ | — |
| Speed | Fast; parallel requests | Depends on the GPU (see 2.2) | — |
| Cost | Pay per use (tokens) | Hardware and electricity only | Free |
| What you need | An API key (`ANTHROPIC_API_KEY`) | Ollama installed, a model pulled; ideally an NVIDIA GPU (≥ 4 GB) or an Apple Silicon Mac | Nothing |
| Choose it when | Documents may leave the company; you want quality and speed | Documents are confidential, or you work offline | Demo, training, tests |

Without any backend, STRADA still runs: matrices, decisions, dashboards and glossary work; the AI
features stay idle.

### 1.2 Which database?

| | **SQLite** (default) | **PostgreSQL** (+ pgvector) |
|---|---|---|
| Set-up | Nothing: a file, `db/strada.db` | A PostgreSQL 16 server with the pgvector extension |
| Users | One machine, a few users at a time | A team, a server, several users at once |
| Vector search (RAG) | ChromaDB file in `db/chroma` | ChromaDB, or pgvector inside PostgreSQL |
| Back-up | Copy `db/` while STRADA is stopped (or `sqlite3 .backup`) | `pg_dump`, plus `db/` (keys) |
| Choose it when | Personal or small-team use, evaluation | Shared server, larger corpora, IT-run back-ups |

You can start with SQLite and move later: see `POSTGRES_SETUP.md` and `scripts/sqlite_to_postgres.py`.

### 1.3 Which operating system?

| | Windows 10 / 11 | Linux | macOS | Docker |
|---|---|---|---|---|
| Scripts | `setup_env.bat`, `start.bat` | `setup_env.sh`, `start.sh` | `setup_env.sh`, `start.sh` | `docker compose up -d` |
| Tested | Yes (development machine) | Yes (CI and tests) | Scripts only | Image builds; compose starts PostgreSQL + STRADA |
| Local AI | Ollama for Windows, NVIDIA GPU | Ollama, NVIDIA GPU | Ollama uses the Apple GPU (Metal) | Ollama on the host (`host.docker.internal`) |
| AI activity monitor (`tools/ai_monitor`) | Yes | No (Windows API) | No | No |

### 1.4 Where are documents stored?

Uploaded documents are kept in **`uploads/<project>/`** inside the STRADA folder, unless an
administrator sets another folder in **Settings → Paths** (a shared drive, a larger disk). Exports
go to `exports/<project>/`. Back these folders up with the database.

---

## 2. Requirements

### 2.1 Software

| Component | Version | Notes |
|---|---|---|
| Python | **3.11 to 3.13** (3.13 recommended) | `constraints.txt` pins the versions tested with 3.13 |
| pip | recent | `python -m pip install --upgrade pip` |
| Git | optional | to follow updates |
| Ollama | latest | only for the local AI |
| PostgreSQL | 16 with pgvector | only for the PostgreSQL option (the Docker image `pgvector/pgvector:pg16` has both) |
| Microsoft Visual C++ Redistributable | latest | Windows, needed by PyTorch (sentence-transformers) |

### 2.2 Hardware

| Use | CPU | RAM | Disk | GPU |
|---|---|---|---|---|
| Cloud AI or no AI | 4 cores | 8 GB | 5 GB (Python packages ≈ 3 GB) | none |
| Local AI, 4 B model | 8+ cores | 16 GB (32 GB for large imports) | 10 GB | NVIDIA ≥ 4 GB VRAM, or Apple Silicon |
| Local AI, 8 B+ model | 8+ cores | 32 GB | 20 GB | NVIDIA ≥ 8 GB VRAM |
| Large mailboxes (5,000+ e-mails) | 8+ cores | 32 GB+ | corpus size × 3 | as above |

On a 4 GB card, the whole model must fit in video memory to be fast: external screens connected to
the NVIDIA card take part of it (see 5.3).

### 2.3 Files that must be present

- `data/dom-v2_1-complete.owl` — the DOM taxonomy (shipped in this package). Without it the taxonomy is empty.
- `data/dom_sections.json`, `data/anchor_keywords.yaml`, `data/lexicon.json` — shipped.

---

## 3. Installation

### 3.1 Windows

1. Install Python 3.13 from python.org — tick **Add python.exe to PATH**.
2. Unzip STRADA into a folder **without** special permissions (e.g. `C:\STRADA`, not `Program Files`).
3. Double-click **`setup_env.bat`**: it creates `.venv` and installs `requirements.txt` (10–20 minutes the first time: PyTorch is large).
   For the exact tested versions: `.venv\Scripts\activate` then `pip install -r requirements.txt -c constraints.txt`.
4. Copy `.env.example` to `.env` and set at least `STRADA_ADMIN_PASSWORD` (and the AI backend, see 1.1).
5. Double-click **`start.bat`**. It starts Ollama if installed, activates `.venv`, opens the AI activity monitor and starts STRADA; the browser opens on http://localhost:8000.

### 3.2 Linux and macOS

```bash
cd strada
./setup_env.sh                      # creates .venv, installs requirements.txt
cp .env.example .env                # set STRADA_ADMIN_PASSWORD and the AI backend
./start.sh                          # starts Ollama if installed, then STRADA on http://localhost:8000
```

On Debian / Ubuntu install `python3-venv` first. For the exact tested versions:
`source .venv/bin/activate && pip install -r requirements.txt -c constraints.txt`.

### 3.3 Docker (PostgreSQL + STRADA)

```bash
cd strada
export STRADA_ADMIN_PASSWORD='a-long-password'
export STRADA_LLM_BACKEND=anthropic         # or ollama, with Ollama on the host; unset: chosen in Settings → LLM Backend
export ANTHROPIC_API_KEY='sk-ant-…'          # for anthropic only
docker compose up -d                        # builds the image, starts PostgreSQL then STRADA
```

Data lives in the volumes `strada_db`, `strada_uploads`, `strada_logs` and `strada_pgdata`.

### 3.4 First start

- The database is created and brought up to date by the migrations, automatically, at every start.
- Log in as **admin** with `STRADA_ADMIN_PASSWORD` (built-in default `strada2026`, to change at once).
- Two key files are created in `db/` the first time they are needed: `.strada_jwt_secret` (API tokens) and
  `.strada_data_key` (credentials encrypted at rest). **Back them up with the database**: without the data key, stored
  credentials (API keys, mailbox passwords) cannot be read.
- Optional: `python seeds/training_seed.py` creates the training project used by the in-app guides.
- **Licence (AGPL-3.0).** Anyone who uses your installation over a network must be able to get its source:
  the footer link *Source code (AGPL-3.0)* sends the code of the running installation as a zip (no data, keys,
  logs or documents), or points to your repository when `STRADA_SOURCE_URL` is set. Keep it if you modify STRADA.

---

## 4. Optional components

| Component | Install | What it adds |
|---|---|---|
| Named-entity models | `python scripts/download_ner_models.py` (once, online) | Better discovery of people, teams and job titles in documents (GLiNER, spaCy) |
| Optional libraries | `pip install -r requirements-optional.txt` | Language detection, faster fuzzy matching, PDF metadata hints, LDAP stakeholder import |
| Local model | `LLM_ModelFiles\switch-to-qwen3-instruct.bat` (Windows) or the two `ollama` commands it contains | The `qwen3-strada` model (Qwen3 4B Instruct, Q4) |

---

## 5. Local AI (Ollama) — recommended set-up

### 5.1 Model

Use an **instruct** model of 3–4 B parameters in Q4 on a 4 GB card — `qwen3:4b-instruct-2507-q4_K_M`,
installed as `qwen3-strada` by the script above — and set it in Settings → LLM. Avoid "thinking"
models: they write hundreds of hidden tokens before every answer.

### 5.2 Settings

| Where | Setting | Value |
|---|---|---|
| Settings → LLM tuning | `num_ctx` | 9216 |
| Settings → LLM tuning | `num_predict` | 1536 |
| Environment (Ollama) | `OLLAMA_FLASH_ATTENTION` | 1 |
| Environment (Ollama) | `OLLAMA_KV_CACHE_TYPE` | q8_0 |
| Environment (Ollama) | `OLLAMA_NUM_PARALLEL` / `OLLAMA_MAX_LOADED_MODELS` | 1 / 1 |
| Environment (STRADA) | `STRADA_INGEST_WORKERS` | 2 |

On Windows: `setx OLLAMA_KV_CACHE_TYPE q8_0` (and the others), then quit and restart Ollama.

### 5.3 Checking that it runs well

- `ollama ps` should show **100 % GPU**. If part runs on the CPU, free video memory (external screens on the NVIDIA card, Teams, browsers) or lower `num_ctx`.
- The **AI activity monitor** (Windows, opened by `start.bat`) shows GPU and VRAM, the model and how much of it is on the card, tokens per second, and alerts on cut prompts.
- `python tools/ollama_signal_probe.py` checks that the model finds signals in a known passage.

---

## 6. Moving an existing installation

1. Stop STRADA. Copy `db/` (database **and** the two key files), `uploads/` (or your documents folder) and `.env`.
2. Install the new version (section 3) in a new folder and put the copied items back in place.
3. Start: migrations upgrade the database. Projects from before 0.67 whose documents were in the
   system temporary folder (`%TEMP%\strada_docstore`) are still found there; move them to a lasting
   place by setting **Settings → Paths → Document folder** (STRADA moves the files).

---

## 7. Checking the installation

| Check | How |
|---|---|
| Server up | http://localhost:8000/health answers `{"status": "ok", "version": "1.00 RC1"}` |
| Taxonomy loaded | Taxonomy page lists 4 macro-processes, 14 capabilities, 84 sub-capabilities |
| AI backend | Settings → LLM → Test connection |
| Test suite (developers) | `pip install pytest httpx` then `python -m pytest -p no:cacheprovider` (about 15 minutes; `-m "not slow"` for a quick run) |

---

## 8. Architecture in one page

- **Application**: Python, FastAPI, server-rendered Jinja2 pages with HTMX — no JavaScript build step.
- **Database**: SQLAlchemy 2 on SQLite (WAL) or PostgreSQL; 129 idempotent migrations run at start-up.
- **AI**: one dispatcher (`core/pipeline/_anthropic.py`) for Anthropic, Ollama or a mock; documents
  never reach an external API when Ollama is selected. Prompts are fitted to the model's context window.
- **Search**: ChromaDB (or pgvector) with sentence-transformers embeddings; TF-IDF and keyword fallbacks.
- **Graph**: the DOM taxonomy (OWL, loaded once, immutable) and an in-memory NetworkX graph of capability dependencies.
- **Background work**: an ingestion queue (thread pool) for large imports and OS processes for long AI tasks; both resume after a restart.
- **Security**: Argon2id passwords, session cookies, CSRF double-submit, CSP with nonces, credentials encrypted at rest, every object id checked against the project of the URL.
- **Languages**: English source, French, German, Spanish, Italian, Dutch, Portuguese (gettext).

Folder map: see the *Architecture* section of `README.md`; utility scripts: `scripts/README.md`.
