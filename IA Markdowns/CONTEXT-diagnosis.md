# CONTEXT — Expert diagnosis (X-2 to X-8)

Specification: `SPEC-expert-diagnosis.md`. Package `packages/diagnosis/`, routes `api/routes/diagnosis_routes.py`
(prefix `/projects/{project_id}/diagnosis`), templates `web/templates/diagnosis/`. The engine is deterministic and
explainable; the AI only proposes. Nothing in this module writes a DC state indicator, approves a realization or
accepts a risk (DOM-DL P1, P4) — the one write into another module is the roadmap proposal, which creates
*proposed* realizations only.

## 1. Data model (`core/models/diagnosis.py`)

| Table | Migration | Role |
|---|---|---|
| `diag_patterns`, `diag_pattern_obligations`, `diag_pattern_signatures` | m110 | Project pattern catalogue (starts empty), obligations of external changes, typically weak / solid / adds scope signatures. |
| `diag_profiles` (`DiagAssessment`), `diag_hypotheses` | m110 | Assessments (draft → confirmed → superseded) and the hypotheses with the analyst's verdicts. |
| `diag_rules`, `diag_runs`, `diag_findings` | m110 | Versioned rule base per project (admin only), runs, findings (open / addressed / dismissed with a why). |
| `diag_sequences`, `diag_waves` | m113 | X-4 sequencing runs and their waves (increments JSON with the reason of each, constraints applied). |
| `diag_risk_scales`, `diag_risks` | m113 | X-5 versioned risk scale (bands, appetite, evidence window) and the register (computed P and I with their components, override with a why, acceptance link). |
| `re_milestones` (`REMilestone`, in `core/models/dom.py`) | m114 | Major milestones of a realization: name, kind (start / gate / delivery / go_live / other), date label and date, baseline frozen at approval, actual date, status planned / achieved / missed / cancelled. "Overdue" is derived. |
| `diag_start_arbitrations` | m116 | The analyst's arbitration of a start condition: enabler, target, step (`for_level`), `min_level` (NULL = not necessary), why, superseded_at. Read first by `start_threshold`. |
| `diag_increment_estimates` | m117 | Analyst estimates per (capability, level): months, cost + currency, reversibility easy / hard, why; superseded_at. m117 also adds `diag_start_arbitrations.perimeter`. |
| `diag_ai_suggestions` | m113 | X-7 AI proposals: quote, document / passage, capped confidence, provenance, status open / used / ignored. |

## 2. Services

- `intake_service` (X-2) — catalogue, assessment, hypotheses, verdicts.
- `diagnosis_service` (X-3, X-4) — `_facts` (readiness, requirements incl. obligations, contributions, hypotheses),
  `start_threshold` (§6.3: project refinement, else one level below, at least Basic; Basic only under the full-rule
  contribution), rules D-01 … D-08, `run`, `decide`, rule versions. D-08 (tunnel effect): a planned target
  realization starts after its enabler's realization ends although an effect of the enabler reaches the start
  threshold earlier, by more than `slack_days` (default 30).
- `sequence_service` (X-4) — increments (one capability, one level), their dependency graph from contributions
  ≥ threshold and precedence / flow / governance relations (`relations_service.reliance`), groups that wait for one
  another (strongly connected components of the increment graph) built in one wave, layering, constraints in order:
  obligation due dates, risk score, optional capacity cap per wave. Reversibility is not recorded per capability:
  listed as not applied.
  Since 30 Nov 2026 (author: "nécessaire et suffisant", "on ne peut pas faire bouillir l'océan"):
  - options stored in `params.options`: `feeds_blocking` (default false — a `feeds` relation gates only if this is
    on or the relation carries a project readiness condition), `watch_from_pct` (default 50 — contributions between
    it and the D-02 threshold are listed "to watch" on the increment, never gating), `extensions` (default on — the
    scope added by `adds_scope` signatures, to `extension_level`, Basic by default, placed after the required
    increments), `wave_months` (default 3);
  - every increment is `required` (on a gating path to a BP → DC target or an obligation) or deferrable
    (extension), `reference_only` when held only by OWL relations;
  - critical path over the required units (unit duration one wave): latest wave, slack, critical flag, one chain;
    `late` when a required increment ends after its obligation's due date (deadline wave =
    months(start → due) // wave_months);
  - `compute()` is pure (nothing stored), `sequence()` stores it; `variants()` computes four possible paths side by
    side (options chosen, feeds blocking, threshold 50 %, required only).
- Start arbitrations (`diagnosis_service.arbitrate / revoke_arbitration / arbitrations`): prerequisites are all
  required (AND), subject to the analyst's arbitration of the necessary and sufficient per step. Sequence page: each
  increment lists its gates (⛓ engine, ⚖ arbitrated) with an "Arbitrate" form, each watched relation a "Make it
  necessary" form; routes `POST /sequence/arbitrate`, `POST /sequence/arbitrations/{id}/revoke`.
- `estimate_service` — `current / save / revoke` of the increment estimates. `sequence_service.critical_path` schedules
  in months (`_duration`: the longest estimate of the unit, else `wave_months`); increments carry `months`,
  `start`, `end`, `estimate`; the summary carries `required_end_months`, `cost` per currency (required /
  deferrable), `estimated` / `not_estimated`; `_priority` puts the hard-to-reverse after the easy one.
  `roadmap_service._own_window` gives proposed realizations the months of their increments.
- Perimeter: an arbitration with `perimeter` makes the condition met for that step (the target starts there,
  increment field `perimeters`).
- `diagnosis_service._d09` (rule D-09, param `min_impact`) and `progress()` (the guided steps shown by
  `_macros.head`, which the diagnosis templates import `with context`).
- `packages/collection_runs/services/collection_compare_service.compare(db, pid, dc)` (T-02): per collection,
  signals, new ones, promises, PPSD levels at the end; table "Across collections" on `readiness/dc.html`.
- `perturbation_service` — `detect()`: since the stored sequence, new requirements, level drops / progress, late
  realizations (over tolerance or overdue milestone) bringing a required capability, degradation / risk signals on
  one; impact = the same options recomputed now (required levels date before → after, targets newly late, critical
  path change). `resequence()` stores a new sequence (the previous is kept) and opens a What-If scenario with one
  checkpoint per wave end. Nothing is approved.
- `trajectory_service` — read-only data of the Trajectory page: paths (stored + possible), risks (5 × 5 grid, top
  open risks), timeline (`critical_path_service`, honoured critical flag, milestones, today), costs (build budget
  spread over the months of each realization, running cost over its horizon after delivery; committed vs proposed
  kept apart; main currency only, others listed, never converted).
- `packages/matrices/services/re_milestone_service` (m114) — CRUD, label parsing (day, month, quarter, year → last
  day of the period), baseline frozen at the RE approval (`re_plan_service.transition`), slip in days, overdue.
  API `/api/v1/projects/{pid}/realizations/{re}/milestones` (GET, POST), `/milestones/{id}` (PUT, DELETE).
  Milestones are in `critical_path_service.project_critical_path()["milestones"]` and drawn on its Gantt.
- `risk_service` (X-5) — scale (versioned, admin), `components` (P = clamp(1, 5, P_gap + P_dependency + P_pattern −
  P_evidence); I = max(I_exposure, I_nature)), `generate` from open high / critical findings (refresh keeps
  override, owner, status, links), manual risks, override, acceptance link (an accepted risk must point to a
  `RiskAcceptance`), register with heat map and inherited risks (through reliance, never added to a total).
- `roadmap_service` (X-6) — `propose(sequence)`: one proposed realization (`dc_initiative`) per capability and
  wave, one effect per increment and dimension, month windows from the wave order, DC↔RE link and IDF edge, then a
  What-If scenario with one checkpoint per wave end. Once per sequence.
- `ai_service` (X-7) — evidence for open hypotheses, pattern suggestions, ExCom narrative; all through `llm_call()`
  (seam `_call_llm`), literal quote checked against the passages given, confidence capped (one document → low, two
  or more → medium, never high), narrative cites ids `[F12] [W2] [R3]` and unknown ids are reported.

## 3. Assumptions taken while building X-4 (to confirm by the author, SPEC §15)

1. **Default start rule per increment.** The default threshold keeps the enabler one step ahead and never at the
   same level: it is capped one level below the increment. An increment to Basic therefore waits for no default
   threshold (only for project refinements). Without the cap, capabilities that enable one another would all wait
   for one another at Basic. D-02 is unchanged (it reasons on the required level).
2. **Partial perimeter** (§15.1) is not supported: a threshold is reached for the whole capability.
3. A group built together that is larger than the capacity cap is kept in one wave (noted on the wave).

## 4. Pages

Findings · Assessment · Pattern catalogue · Sequence · Trajectory · Risks · AI suggestions · Rules. The Trajectory
page (`/trajectory`, `?variants=1` for the possible paths) draws in SVG, light and dark: capability paths, risk heat
map, Gantt with milestones and today, monthly costs (stacked, committed / proposed / running) and the cumulative on its
own axis; perturbations on top, with `POST /trajectory/resequence`. Writes need analyst or project
admin; the rule base and the risk scale are admin only. Object ids in paths (`risk_id`, `sequence_id`,
`suggestion_id`, …) are checked by `core/object_scope`.

## 5. Tests

`test_diagnosis.py` (X-2, X-3), `test_diagnosis_sequence.py` (staircase, refined cycle, capacity, D-08, roadmap
proposal without tunnel, pages), `test_diagnosis_risk.py` (bands, scale versions, formula, override kept across
refreshes, acceptance link, page), `test_diagnosis_ai.py` (quote rule, cap, provenance, unknown ids, page),
`test_diagnosis_calibration.py` (X-8, `slow`: 12 cases of the 2,000-case library by default,
`STRADA_CALIBRATION_ALL=1` for all; data in `packages/integration/tests/data/dom_use_cases_2000.csv.gz`).
