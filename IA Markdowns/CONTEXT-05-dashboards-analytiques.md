# CONTEXT 05 — Dashboards and foresight

> v0.75 · December 2026. These pages read; the levels come from 02 and the evidence from 03.

## DC dashboard

Per capability and per component (People, Process, System, Data): the level wanted, whether the commitment is met, the
trend, the holder, the budget and roadmap levers, the DO cycle. An anchor with natives shows one line per native
(`unit_service`), never an average.

- `packages/dc_dashboard/services/state_service.py` — `update_dc_state()` and `set_ppsd_level()` are the only writers of
  levels: they keep the history and tell the holder. `get_dc_states_batch()` reads many capabilities in three queries.
- `packages/dc_dashboard/services/native_service.py`, `unit_service.py`.

## SDRI — Strategic Data Risk Index

`compute_sdri()` in the same file: gap between what is wanted and what is met, weighted by the motivation of the signals
and amplified when the capability is poorly mapped (`gap × (2 − best discount)`). It is computed on demand;
`take_sdri_snapshot()` stores a point of the history. Changing the formula changes the comparison with stored points.

## TIF — Temporal Intelligence Framework

- `timeline_service` — one capability on the organisation's timeline (see `CONTEXT-temporality.md`), with the projected
  levels of a What-If scenario when one is chosen.
- `tif_agent_service.generate_tif_projection()` — a written projection, never a number. Confidence is capped by the number
  of history points.
- `tif_analytics_service` — EWMA and change points: internal, for silent drift; not shown as forecasts.
- `tif_service` — revisions of signals, projections against what happened, speed of response.

## ExCom

`/projects/{id}/excom`, seven tabs: BT Alignment, Roadmap Exposure, Budget & Risk, Tensions, Evolution, Strong Signals,
Realizations. `excom_service.get_excom_payload()` feeds the page and both exports (`pdf_service` with ReportLab,
`pptx_service` with python-pptx): a new section must be added to the three. `executive_summary_service` writes the
headline, the health scores and the alerts. It is the landing page of a reader.

## Other views

| Page | Service |
|---|---|
| Readiness | `packages/readiness/services/readiness_service.py`, `SPEC-dc-readiness.md` |
| Diagnosis, trajectory, risks | `CONTEXT-diagnosis.md` |
| What-If | `CONTEXT-whatif.md` |
| Continuity | `packages/continuity/services/continuity_service.py` |
| Value of the work, Evidence map | `packages/documents/services/analyst_service.py` |
