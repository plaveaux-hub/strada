# CONTEXT — Current and target levels (decisions of 15 and 17 November 2026)

## Decisions (author)

- The 1-to-5 maturity scale is removed everywhere. It carries no meaning in DOM. The word
  "maturity" is no longer used for levels (UI, glossary, lexicon, code comments).
- The only scale is **Leading / On Par / Basic** ("Absent" is kept where a capability may not exist).
- **Every constituent element carries the same pair, each with its justification ("why"):**
  - **current level** — the finding: where the organisation stands today, as assessed by the analyst;
  - **target level** — the vision: the level of commitment wanted by management for the future.
  Example: a Critical Capability needed for a Business Target is assessed Basic today, and On Par
  is the position needed to reach the target.

## Who carries what (author's vision, 17 November 2026)

- Business Targets result from the strategic analysis that steers the company. They come from the
  ExCom or the Heads of, define the changes "at a coarse grain", at a 1-to-5-year horizon.
- Critical Capabilities and Business Processes frame how the organisation works and will work. The
  Heads of and managers are responsible, under the governance of the COO.
- The CDO and the Data Office carry the vertical (BT, CC, BP) specific to data management. Data is
  everywhere, both the measure of reality and the assessment of each OU's operating context: the
  Data Office is a transverse function and an enabler.
- From the modelling point of view the Data Office is an organisational unit like any other: its
  own BT / CC / BP are not distinguished from the rest of the organisation's in a project.
- STRADA does not manage the enterprise model; it contributes to it through the Data Capabilities.
  Only DCs are managed completely (current and target levels, computed status, signals, decisions,
  realizations). The levels, notes and "carried by" on BT / CC / BP and on matrix links record the
  organisation's own view as reported: STRADA does not consolidate them, check them against each
  other, or cascade them down the chain (decision of 17 November 2026; the former backlog item F-05
  is closed for that reason).
- Decisions are the company's, validated by the ExCom: STRADA records who **carries** a BT / CC / BP
  (`carried_by_stakeholder_id` or `carried_by_user_id`), never who decided it.

## BT / CC / BP assessment inferred from the documents

BT, CC and BP are documented by hand or inferred from the document collections; STRADA reflects
their lineage and the coherence defined outside the data organisational unit.
- The signal detection prompt asks, for a BT / CC / BP signal, the current level, the level
  wanted, a "why" for each and who carries the element — **only when the passage states them**,
  never inferred or completed. `extract_node_assessment()` keeps valid values only
  (leading / on_par / basic; a name, not a team or a job title) into `signals.assess_*` (m097).
- **Exception to the "current level is never AI-suggested" rule, decided by the author on
  17 November 2026:** for BT / CC / BP the AI transcribes what the organisation writes about itself;
  it does not judge. DCs and matrix links stay under the rule.
- The review page shows the proposal on the signal; the Reformulate dialog lets the analyst
  correct or remove it. Nothing reaches the node before the signal is validated.
- On validation, `node_assessment_service.apply_signal_assessment()` writes the levels and notes,
  each note ending with "[Source: <document>, p. <page>]", matches the named person to a stakeholder
  (or creates one, source `ai_proposal`), adds an EvidenceLink from the passage to the node and a
  node-history entry. Values the passage does not state are left untouched.

## Where the pair lives

| Element | Current level | Target level | Notes ("why") |
|---|---|---|---|
| Matrix link BT->CC, CC->BP, BP->DC (`project_edges`) | `current_level` | `target_level` | `current_note`, `target_note` (plus `impact`, `impact_note`) |
| BT, CC, BP node (`project_nodes`) | `current_level` | `target_level` | `current_note`, `target_note` |
| DC, per People / Process / System / Data (`dc_state_indicators`, dimension `ppsd`) | `current_level` | `commitment_level` | `current_note`, `commitment_note` |

Values: leading, on_par, basic (matrix links also accept `na`; DC dimensions also accept `absent`);
NULL means not assessed / not set.

## DC: the status is computed, never entered

`dc_state_indicators.current_value` (dimension `ppsd`) holds the **commitment status**:
met | partially_met | not_met | unknown. It is computed by `commitment_status_for(current, target)`:
current >= target: met; one step below: partially_met; lower, or absent: not_met; a level missing:
unknown. It is recomputed by `state_service.set_ppsd_level()` each time a level changes.

- `update_dc_state(dimension="ppsd", new_value=<level>)` records the **current level** (this is what
  an arbitrated strong signal does). Writing a status directly is refused.
- The target level is changed only by an analyst edit, never by a signal.
- Journal (`dc_state_history`): `current_level` and `commitment` dimensions for the two levels,
  `ppsd` for the computed status. Rows older than m094 hold level words under `ppsd`; trend code
  ignores them.
- ExCom alignment and risk, SDRI, health score, trends, TIF and decision drift are computed on the
  status (met = 1.0, partially_met = 0.5, not_met = 0.0; not assessed counts as not met in ExCom and
  SDRI, and is left out of the health score when no dimension is assessed).
- Realization effects (`re_effects.to_level`): the level a Realization brings a dimension to; an
  effect is met when the capability's current level has reached it.

## Migrations

- **m094** — adds `commitment_level`; turns the former observed PPSD value into a status, taking as
  target the highest `target_level` on the BP->DC links of the DC; journals the former value;
  renames the four seeded glossary terms.
- **m095** — adds the current/target/note columns on `project_nodes` and `current_level`,
  `current_note`, `commitment_note` on `dc_state_indicators`; copies the level observed before m094
  back into `current_level` (from the m094 journal rows). Nothing entered before is lost.

## OWL

`MaturityLevel` (5 individuals) replaced by `CommitmentLevel` (Leading, OnPar, Basic);
`targetMaturityScore` -> `hasCommitmentLevel` (4-5 -> Leading, 3 -> On Par, 1-2 -> Basic);
`maturityScore` dropped and replaced by a computed `commitmentStatus`; `typicalMaturityEntry` ->
`typicalCommitmentEntry`. `requiredCMMI_IT` / `requiredCMMI_Org` on the 12 frameworks are kept
(external standard). The OWL does not yet carry a "current level" property on assessments.

## Names kept on purpose

Internal identifiers that still contain "maturity" and are not shown to users:
`consequence_projections.capability_maturity` (holds statuses), passage metadata
`maturity_relevance`, `document_maturity` (draft / final state of a document), and the Data Office
indicator "Analytical maturity" (0-100 revision rate). None of them is a 1-to-5 scale or a level.

## Not done

- The node lists and the ExCom views do not show the BT / CC / BP assessment (detail page only).
- Seeded glossary definitions of Leading / On Par / Basic describe the target meaning only.
- Word documents (Full DOM, Frameworks guide): the passages describing Levels 1 to 5 are the
  author's text and are still to be rewritten.
- OWL prose (definitions, gap descriptions such as "4/5 (Finance)") still uses the word "maturity".
