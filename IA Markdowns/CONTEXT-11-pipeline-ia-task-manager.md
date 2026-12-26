# CONTEXT 11 — AI dispatcher and tasks

> v0.75 · December 2026

## One way out

Every call goes through `llm_call()` in `core/pipeline/_anthropic.py`. It reads the backend
(`_get_backend_config()`), fits the prompt, calls, retries, counts the tokens. Never call a provider elsewhere: this is what
keeps a confidential corpus on the machine when Ollama is chosen (`tests/test_llm_routing.py`).

| Backend | Notes |
|---|---|
| `anthropic` | Model chosen in Settings → Administration (`llm.anthropic_model`, list read from the API), or `STRADA_ANTHROPIC_MODEL`; default `ANTHROPIC_MODEL`. A parameter the model refuses is left out and remembered. Stable parts of the prompt are cached |
| `ollama` | Local model (`qwen3-strada` recommended). `fit_prompt_to_context()` cuts to `num_ctx`; a reply that repeats itself is stopped |
| `mock` | Fixed replies for the tests |

Settings → Administration also holds the local AI tuning (`api/routes/llm_tuning.py`) and the search index
(`api/routes/rag_index.py`, `rag_index_service.py`: when an index is out of date, STRADA says so and rebuilds it on request).

**Model pin** — `model_pin_service`: a project keeps the model of its runs; an administrator may pin another one, with a
reason, because two models do not find the same signals. Its embedding model is fixed once it holds data. To compare, replay a run (see 03).

## Tasks

Long work runs in its own OS process (`packages/task_manager`), so that it can be stopped and does not block the pages.
Types: `matrix_batch`, `corpus_run`, `analysis_run`, `signal_rerun`, and `llm_call` for single calls (suggestion, stakeholder
and unit discovery, node discovery, brief, narrative…). `worker_process.py` dispatches; `task_runner.py` resumes what a
restart interrupted; the task panel lists and stops (`/api/v1/admin/tasks`).

To add a job: a handler in `worker_process.py`, `task_service.create_task()`, then `process_registry`.

## Quality of the AI

`signal_quality_service` (precision and recall from the arbitrations), `golden_dataset_service`, `rag_quality_service`,
`backend_equivalence_service`, `signal_calibration_service`; pages *Quality Metrics*, *Calibration* and Project Settings →
Signal Quality.

## Do not break

- Confidence never exceeds the evidence.
- Every signal keeps its backend, model and prompt version.
- Release the database before the call: SQLite has one writer.
- The AI never writes a level, never signs, never moves an anchor.
