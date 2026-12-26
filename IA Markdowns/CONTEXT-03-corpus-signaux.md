# CONTEXT 03 — Documents, runs and signals

> v0.75 · December 2026

## From a document to a signal

1. **Intake** — upload, archive (.zip), e-mail or ticket. `ingestion_queue` extracts, segments and classifies in the
   background; `mail_triage_service` sets aside automatic messages and quoted history without calling the AI.
2. **Corpus run** — the passages of the chosen documents are read in the order the documents were written.
   `detect_node_signals()` returns signals; each must quote its passage, or it is dropped (`keep_traceable`).
   Duplicates of a run are merged.
3. **Anchor check** — the signal is compared with the specification sections of the DOM capabilities; a doubtful anchor is
   flagged with better candidates. Nothing moves by itself.
4. **Alignment, then arbitration** — a semantic engineer (or the analyst) settles the anchors; the analyst validates,
   reformulates, defers or rejects. A panel says what the decision changed.
5. **Closure** — when the last signal is arbitrated, the closure report sums up the run.

Between two period runs, the **continuous intake** (`flux_service`, per project, off by default) runs once a night on
what arrived since; the period run then leaves out what it already read.

## Signal

One analytical statement: description, excerpt, `ppsd_dimension` (People, Process, System, Data, and the levers Budget
and Roadmap), direction, motivation, intensity, confidence, `dc_anchor_id`, assertion type (declared or inferred) and its
times (see `CONTEXT-temporality.md`). It may also bear on natives and on further capabilities (`signal_dc_targets`).

- **Declared** signals may update the level of a component at validation (`strong_signal_service`); **inferred** ones may not.
- **Tension** — two validated signals contradict each other on one capability, or a promise expired.
- **Rupture** — a component fails; the capabilities and realizations it exposes and its recovery are followed
  (`rupture_service`).
- **Shadow** signals come from a replay and stay out of every analysis (`core/shadow.py`).

## Files

| File | Role |
|---|---|
| `core/pipeline/signal_service.py` | Detection prompts and their MANDATORY REJECTION GATE (business figures are not signals) |
| `core/pipeline/passage_enrichment_service.py` | Context added to the prompt, eight conditional sections |
| `packages/documents/services/corpus_service.py` | Corpus runs |
| `packages/documents/services/run_context_service.py`, `replay_service.py` | Manifest, resume, replay, comparison |
| `packages/documents/services/signal_service.py`, `tension_service.py`, `rupture_service.py` | Arbitration and its effects |
| `packages/documents/services/signal_targets_service.py`, `anchor_check_service.py` | Capabilities of a signal |
| `packages/documents/services/analyst_service.py` | My work, value ledger, evidence map, closure |
| `packages/documents/services/arrival_service.py` | Arrivals: volumes, delays, silent channels |
| `packages/documents/services/document_deletion_service.py` | Deleting a document and only what came from it |
| `api/routes/documents_crud.py`, `corpus_routes.py`, `analysis_routes.py`, `signal_routes.py`, `metadata_routes.py`, `analyst_routes.py` | Pages |

## Do not break

- The rejection gate and the traceability rule.
- An undated signal cannot be validated.
- The run keeps its engine: a project is pinned to its model.
- No AI call while a write transaction is open.
- An annotation or a context section that fails must not stop the detection.
