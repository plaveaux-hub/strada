# CONTEXT 04 — Decisions (DOM-DL)

> v0.75 · December 2026. Reference: the DOM-DL paper; gaps and choices in `REVIEW-dom-dl-adequacy-2026-12-25.md`.

## Life of a case

`draft → qualified → options_ready → validated → executing → monitoring → closed`, or `abandoned` before the signature
(`VALID_TRANSITIONS` in `api/routes/decisions/_shared.py`). `validated` is reached only by a signature.

| Step | What happens | Service |
|---|---|---|
| Open | From a signal, a tension or a rupture | `api/routes/decisions/cases.py` |
| Qualify | Builds the causal tree, the triage, the options and the brief | `case_preparation_service` |
| Triage | Level 1 to 3 from facts: capabilities reached, budget, roadmap, regulation, irreversibility | `auto_triage_service` |
| Options | Levers chosen from the facts of the case, actions taken from the project's library | `option_generator_service`, `action_library_service` |
| Evaluate | Eligibility, usability, feasibility; then the Pareto front and the sufficiency threshold | `evaluation_service`, `euf_service`, `pareto_service` |
| Choose | Proposes an option; the others stay open | `selection_service` |
| Sign | At the level of the triage | `validation_service` |
| Execute | Tasks, from the actions of the option | `api/routes/decisions/tasks.py` |
| Monitor | Expected consequences, dated per capability; drift | `consequence_service`, `drift_scheduler` |

`case_journey_service` tells the page where the case stands, what comes next and whose turn it is.

## Rules

- **Choosing is not deciding.** `select_option` leaves the case in `options_ready`. `signature_blockers` lists what is
  missing: the four eligibility criteria at level 1, the thirteen criteria above.
- **Who signs.** Level 1: an analyst. Level 2: a CDO of the project (several are possible; each may sign). Level 3: the
  Executive Committee decides outside STRADA from the decision pack; a CDO records the decision and its reference
  (`ValidationRecord.external_evidence_ref`). Nobody gets an ExCom account. A signature exists only in STRADA: no e-mail.
- **Level.** `computed_level` is kept. Any writer may raise it; only a CDO goes below. Level 3 from six capabilities, a
  cascade of three, an irreversible option, a regulation, or no sufficient option.
- **No invented value.** A criterion is *assessed* (by a person), *derived* (computed, with its evidence) or *not assessed*
  (left out of the total). An incomplete option is neither sufficient nor ranked before a complete one.
- **Thresholds.** Eliminatory 0.15; sufficiency 0.45 / 0.45 / 0.30; settings `dom_dl.euf.*`, changed with a reason.
- **AI.** One rule, `evaluation_service.ai_effect`: the multiplier acts on effort only, for the share that the active AI
  Policy Profile allows.
- **Cascade.** Through the typed DC-DC relations of weight 4 and more (`propagation_service`), never the matrices.
- **Contingency.** The loss of a critical resource evaluates the option again and reopens the case when it no longer
  holds (`contingency_service`).
- **Drift.** An open drift is never duplicated (`raise_drift`). Before the date of a capability, only a fall counts.
- **Brief.** Frozen at the signature. When a case is sent back, the signed text is kept.

## Reviews and learning

`cadenced_review_service` freezes the portfolio of a period, writes the narrative and exports the pack (PDF, PowerPoint).
`inter_cycle_learning_service`, `euf_calibration_service` and `longitudinal_metrics_service` read closed cases.

## Pages

`/projects/{id}/decisions`, `…/decisions/{case_id}` and its `causal-tree`, `evaluation`, `brief`, `commitment`, `record`;
`…/decisions/action-library`, `…/decisions/reviews`, `…/decisions/portfolio`, `…/decisions/quality`. JSON under
`/api/v1/projects/{id}/decisions`.

## Do not break

- `DecisionCase.status` changes only through the transition route and `validate_case`.
- Both schedulers start once, in `api/main.py`.
- `generate_brief_with_llm()` writes the brief of a case; `generate_excom_narrative()` the narrative of a review.
