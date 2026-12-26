# CONTEXT — What-If mode (F-04)

Built 17 November 2026. Specification: `SPEC-what-if.md`. A scenario tests a plan of action on a
copy of today's picture; nothing in this module writes to live analytical data. A scenario becomes a
decision only when promoted to a decision case (as an option) and decided there (DOM-DL P1).

## 1. Data model (`core/models/whatif.py`, migration `m102_whatif.py`)

| Table | Purpose |
|---|---|
| `dc_natives` | Capabilities as the organisation names them (project, name unique per project, owner OU, description). Backfilled from distinct `DCMapping.ou_name`. |
| `dc_native_levels` | Optional own current / target level per PPSD dimension of a native, with why. |
| `dc_mappings.native_id` | Links a mapping row to a native. Anchor ↔ native is many-to-many; a native without anchor has no mapping row (`dom_dc_id` stays NOT NULL). |
| `dc_prerequisites` | Project layer of prerequisites: `source` / `target` keys (`a:<dom id>` anchor, `n:<id>` native), dimension (`all` or PPSD), `min_level`, action `add` / `override` / `waive`, why (mandatory). |
| `whatif_scenarios` | name, purpose, checkpoints (JSON list of temporal labels), mutations (JSON list, each with its why), status draft / shared / promoted / archived, promoted case / option, last computed. |

The OWL (`data/dom-v2_1-complete.owl`) declares `dom:Prerequisite` and its properties; no instance
yet (backlog C-07). `core/taxonomy_prerequisites.py` parses them (`default_prerequisites()`, cached).

## 2. Services (`packages/whatif/services/`)

- `state_service.build_snapshot(db, project_id, today)` — pure-data picture: nodes (anchors from the
  DC state indicators, natives with their anchors and own levels), realizations (plans, budgets,
  lifecycle), DC↔RE links with F-01 shares, effects (`REEffect`, dated by `core/temporal`),
  prerequisites (taxonomy layer, then project: override replaces, waive removes and is listed in
  `waived`), stake (DCs reached from a BT through IMP → ICT → ICT at critical / highly significant).
- `simulation_service` — pure engine, no DB. `apply_mutations` (12 types: set_level, set_target,
  shift_re, set_re, cancel_re, add_re, add_effect, set_effect, remove_effect, set_share,
  add_prereq, remove_prereq; unapplicable ones are returned as notes, never raise), `simulate`
  (ranks absent 0 < basic 1 < on_par 2 < leading 3; effects raise, an "absent" effect lowers;
  prerequisites hold effects until the source holds the level — heap-ordered cascade; a prerequisite
  on an anchor also binds its natives; an anchor whose full-coverage natives carry levels takes the
  weakest), `run`, `compare` (Pareto on targets-met share, last target date, reversibility, build
  budget when one currency). Sufficiency is reported, not ranked (DOM-DL P3); reversibility = share
  of mutations that are delays or assumptions (P5).
- `scenario_service` — CRUD of scenarios and mutations (why required), duplicate, compute (always
  recomputed on today's picture, delta vs the baseline), compare, `describe`, `promote` (creates a
  `DecisionOption` with dependency `{"type": "whatif_scenario", ...}`), natives and prerequisites
  editing.

## 3. Routes and pages (`api/routes/whatif_routes.py`, `web/templates/whatif/`)

Prefix `/projects/{project_id}/whatif`; fixed routes are declared before `/{scenario_id}`.
Pages: index (list + new), scenario (result cards, targets with trajectory per checkpoint, held
effects, critical path, contributive budget, changes, promotion), compare (`?ids=` 2 to 4),
natives, prerequisites. Writes need analyst or project admin (central route guard + `can_write`);
readers see pages without forms. Sidebar: "What-If" under Decide.

## 4. Tests

- `packages/whatif/tests/test_simulation_engine.py` — engine on small graphs (9).
- `packages/integration/tests/test_whatif.py` — snapshot from live data, prerequisite layers,
  natives many-to-many and unanchored, pages / mutations / compare / promote, m102 backfill and
  idempotence, reader denied (7).

## 5. Since the first version

The TIF timeline draws the projected levels of a chosen scenario (`timeline_service.projected_events`). Still open:
taxonomy default prerequisites (C-07, author work).
