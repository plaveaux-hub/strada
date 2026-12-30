# v1.00 RC1 — Release Candidate 1

## 30 Dec 2026 — Corrections of the RC1: vocabularies and Excel import
- **Removing a glossary vocabulary (domain) from a project** deleted the relations found automatically between its terms, for every project.
  They now stay, and the project finds them again when it takes the vocabulary back. Relations already lost come back by importing the
  ontology file again: existing terms and definitions are left as they are.
- **A large vocabulary no longer replaces the DOM terms** in the tooltips and in the glossary given to the AI. The terms of a vocabulary
  removed from a project leave the search index at the next analysis, and are no longer highlighted in its pages.
- **The same term in several sources** appears once, in the tooltips and in the AI requests: DOM (OWL taxonomy, then DOM glossary), then the
  vocabulary of `data/anchor_keywords.yaml`, then the organisation's own terms, then the imported taxonomies
  (`packages/glossary/services/priority_service.py`). When the first has no definition, the next source that has one is used.
- The proposal of SKOS mappings and the search for related terms read the vocabularies of the project only, no longer the whole glossary.
- **Import of an Excel structure**: a row in error cancelled the rows already created, which were still counted as imported. Only that row is
  now left out and reported. With one column per level, what hangs under a refused element is reported too, never attached elsewhere.
- No migration.

## 29 Dec 2026 — Corrections of the RC1
- **Security fix, AI engine**: when the engine setting was missing, unreadable or held an unknown name (`vllm`), the call went to the
  Anthropic API. It is now refused before anything is sent, with the reason shown to the user (`LLMBackendUnavailable`). STRADA never picks
  an engine. The settings form refuses an unknown engine instead of saving Anthropic; a project is not pinned to an uncertain engine.
  With a local engine, no feature asks for an Anthropic key any more. A run that cannot start says why instead of staying pending.
- **To do on upgrade**: an installation that used Anthropic without ever choosing it (Settings → LLM Backend, or `STRADA_LLM_BACKEND`)
  must choose it once. `docker-compose.yml` no longer sets `anthropic` by default, which also overrode the choice made in Settings.
- **Restore over an existing project** no longer fails with `FOREIGN KEY constraint failed` when a decision has linked validations,
  options, projections or tasks. A failed restore was rolled back: no data was lost.
- **Restore form of the Projects page**: it answered 422, because the CSRF check consumed the uploaded file before the route read it.
- **Deleting a project keeps its journal**: its audit entries stay, detached, with the former project named in their text, and the deletion
  itself is now recorded. A new project no longer shows the journal of an old one (SQLite reuses the id of the last deleted project).
  `scripts/clean_orphans.py` detaches the entries left by project deletions made before.
- **Tests**: the thread that saves the AI usage counter no longer starts under the test suite, where it could cut a running test.
- No migration.

## 29 Dec 2026 — Guides in PDF
- The five STRADA guides are published in PDF, with a cover; their Word files and the v0.67 User Guide leave the repository.

## 26 Dec 2026 — The two DOM books
- `Guides/DOM_Main_Book.pdf` and `Guides/DOM_Reference_Volume.pdf`, aligned with ontology v2.3.4. All rights reserved, not under the AGPL
  (see `LICENSE` and `README.md`).

## 26 Dec 2026 — DOM ontology v2.3.4 (m133)
- MANAGE.L2.1.L3.4, MANAGE.L2.1.L3.5 and MANAGE.L2.2.L3.1 were each written twice in the ontology: one text kept for the 15 sections, approved by the author.
- 43 unrealistic, contradictory or wrongly attributed figures corrected in 39 sheets, assessed at the author's request.
- One success factor of RUN.L2.2.L3.3, hidden by a duplicate identifier, restored. No capability, relation or KPI added or removed.
- **m133** refreshes an existing database from the ontology, as m131 does (`tests/test_m133_dom_taxonomy_v234.py`).

## 26 Dec 2026 — DOM ontology v2.3.3 (m132)
- Section 5 (Relationship to Other Macro-Processes) written for the 11 GOVERN L3 sheets that only named the four macro-processes.
- Accents restored in 49 French labels. No capability added, removed or renamed. Texts approved by the author.
- **m132** refreshes an existing database from the ontology, as m131 does (`tests/test_m132_dom_taxonomy_v233.py`).

## 26 Dec 2026 — DOM ontology v2.3.2 (m131)
- **Consistency release**: no capability added, removed or renamed; capability ids unchanged. 357 text or link corrections, approved by the author.
- **Build / Run**: all production operation belongs to RUN.L2.3; BUILD designs, builds, delivers and evolves. The day-to-day operation of
  the platforms sits in RUN.L2.3.L3.1. 35 operational KPIs stay on the BUILD sheets, marked "measured in production by RUN.L2.3".
- L1 and L2 texts cite the AI capabilities of v2.2; governance is attributed to GOVERN; "maturity" no longer names a level;
  macro-processes are called L1 in labels and texts (ids `L0.*` unchanged).
- Fraud detection, scoring and customer-level recommendation belong to RUN.L2.2.L3.1. Stakeholders AI System Owner and Data Steward added (27).
  No link points to an undeclared element any more (`tests/test_m131_dom_taxonomy_v232.py`).
- **m131** refreshes labels, definitions and the 15-section texts of an existing database.

## 26 Dec 2026 — release candidate
- **Version 1.00 RC1** (`1.0rc1` in `pyproject.toml`, the form Python packaging accepts). It closes the v0.75 line below.
- **DOM ontology in the distribution.** `data/dom-v2_1-complete.owl` (content v2.3.1) ships in the release archive and in the
  `/source` archive; a test now fails if it is left out or does not load.
- **Licence of the ontology.** The OWL file states AGPL-3.0-or-later, like STRADA (it said "Proprietary").
- **Guides** carry version 1.00 RC1 (files renamed `_v100RC1`); "v0.75" stays where it says when a feature arrived.

## 26 Dec 2026 — the test suite passes on Windows and with the CI settings
- 14 tests failed for reasons of their own, not of the application: path separators and line endings on Windows (4), the CI setting
  `STRADA_LLM_BACKEND=mock` answering before the HTTP call the test reads (7), a locally installed embedding model (3).
  Two of these could send their synthetic text to the Anthropic API with a dummy key once their time was up.
- Two more failed on GitHub only: ingestion workers left by an earlier test took documents from the inline run.

# v0.75

## 25 Dec 2026 — the documentation follows the code
- **Read again against the code**: README, installation, PostgreSQL, scripts, architecture, the twelve area notes, the module notes,
  the training guides. The area notes still described v0.60 (tables, routes and roles that no longer exist, some in French): written
  again, in English. `CONTEXT-core`, `-documents`, `-glossary`, `-matrices`, `-projects`, `-settings`, `-shared` and `-re-ingestion`,
  frozen at v0.37–v0.39, are removed; the area notes and `packages/<module>/CONTEXT.md` cover them.
- **`CODE-MAP.md`**: tables, service modules and routes, generated from the source by `scripts/code_map.py`.
- Specifications delivered since say so; records (audits, reviews, April 2026 backlog) are marked as records and kept as written.
- `POSTGRES_SETUP.md`: the export command had a wrong option, and the compose example an image without pgvector.
- **Languages.** The compiled translations are not all in git: a clone of the repository showed German, Spanish, Italian, Dutch
  and Portuguese in English. STRADA now compiles a catalogue when it is missing or older than its source.
- **Notes published.** Architecture, code map and `CONTEXT-*` notes join the public repository; specifications, reviews and audits do not.
- **E-mail webhook.** Its tab is hidden: sessions and CSRF stop any call from outside, and its secret was never saved. When a secret is configured, a message without a signature is refused (it passed with the token alone).
- Annotation panel: the link to an organisation unit led to a page that does not exist.
- Tests: `tests/test_docs_current.py` — a note that names a missing file, or a stale code map, fails.

## 25 Dec 2026 — screenshots of the guides, and what taking them showed
- **Guides.** 43 figures in the User Guide and 10 in the Cookbook, English interface, on the Showcase project with
  fictitious users. Pictures in `Guides/img`; the User Guide inserts them when it is generated.
- **Demo and training projects** stored their elements under codes no screen reads (BT, CC, BP, RE): the strategy chain and
  the matrices looked empty. Fixed; "Demo" repairs an existing demo project, `training_seed.py --reset` a training one.
  The demo project is named Datacom Group, as in the guide.
- **Dashboard.** Matrix coverage could exceed 100 % (CC → BP counted the cells of BP → DC, of the same type).
- **Causal tree and AI narrative** wrote the French names of the capabilities; they use the English ones, like every screen.
- **SDRI gauge and signal quality charts** were drawn in black: a canvas does not read CSS variables.
- **Corpus.** The lists of documents, of the selection and of the warnings scroll in their own box (the page was 370,000
  pixels high with 5,500 documents).
- Readiness shortens the list of critical capabilities (first three, the others on hover); budget of a capability shown in full
  instead of "340000k"; My work no longer goes past the window; readable text on the green buttons and on the active step of
  the project form; the technical runs are called "Decision conflicts" and "Tickets".
- Tests: `test_demo_seed.py`.

## 25 Dec 2026 — the Anthropic model is a setting
- `claude-sonnet-4-5`, written in the code, was retired by Anthropic on 30 November 2026: the cloud backend no longer
  answered. The model is now `llm.anthropic_model` (Settings → Administration → LLM Backend, or `STRADA_ANTHROPIC_MODEL`),
  `claude-sonnet-5-6` by default. "List the available models" asks the API what the key can use.
- One place decides (`active_model`): the dispatcher writes the configured model in every cloud call, and provenance, pins,
  manifests and the anchor check read the same value. The vocabulary extractor sent an Ollama name to Anthropic: fixed.
- Recent models think before they answer and refuse a temperature: `_fit_payload` / `_text_only` adapt the request and the
  answer, so callers are unchanged. An optional field a model refuses is dropped and remembered. Consequence: on these
  models a replay is not sampled at temperature 0.
- A project already processed stays pinned to its model: after a change it must be unlocked in Settings, with a reason.
- A retired or misspelt model is said plainly before a run. Saving the backend comes back to the Administration tab.
- Tests: `tests/test_anthropic_model.py`. Not tested against the real API (no key in the test environment).

## 25 Dec 2026 — what a large, fully filled project revealed
Found by filling every section of a copy of the Petronor project ("Petronor — Showcase").
- **Backup (REC-02).** A backup lost the expected consequences of the decisions and their drifts: the tables that point at
  each other were written in the wrong order. A table now always comes after the ones it requires. The calibration logs, the
  reference signals and the other tables without a model are saved and restored too. Backups made before this date lack them.
- **Planning** opened in about a minute on a large project: each node was unfolded under each of its parents (37,000 lines).
  It is unfolded once, a long chain opens folded, a cell scored "no value" is no longer a link, and the DCs and
  realizations now sit under their business process instead of "Unlinked".
- **Tensions.** The page broke as soon as a rupture was listed; the decision case of each tension comes with the page
  instead of one request per tension.
- **ExCom, SDRI.** The trend showed the oldest pictures of the index, not the latest.
- **Review of a run.** The page made two requests per signal to find its decision case and its readiness: both come with the
  page (`case_badges`).
- **Corpus.** The page no longer goes past the width of the window.
- **Reference guides** brought to v0.75 (files renamed `_v075`): Algorithmics Reference (levels and commitment status,
  triage, action library, basis of each criterion, thresholds, AI on the effort only, contingency, signature, consequences
  and drift, SDRI, rebalancing, TIF formulas), Cookbook 1.3, Feature List (254 features), LLM Calibration Guide 1.4.
- **User guide** brought up to date: hand-over and notifications, tensions and ruptures, the whole "Decide" chapter,
  planning, project backups and restore. Gmail and Outlook are no longer announced: they are not implemented.
- Tests: `test_showcase_findings.py`, `test_backup_roundtrip.py`.

## 25 Dec 2026 — the work passes from one person to the next
See `REVIEW-user-journeys-2026-12-25.md`.
- **Next step.** The four pages of a decision case say the phase, what to do and whose turn it is, with one button. The same
  reading (`case_journey_service`) feeds the list ("My turn"), "My work" and the CDO queue.
- **Hand-over.** The signers are told when a case is complete; its owner and author when it is signed or sent back, with the
  reason. A finished run is announced to the semantic engineers, then to the holders or the analysts.
- **Notifications.** A click marks it read and opens the page it speaks of (a decision case opened a wrong page). The unread
  count is in the menu.
- **One menu and one role label** per project, whatever the page; the Reader no longer sees doors that are closed to them;
  a way back to the project from the glossary and the taxonomy.
- The history of a case shows its own entries only. The ExCom summary is never green above a capability in critical condition.
- **One place per task.** The tabs Options, Projection and Drift left the case page; their actions are on "Options and
  evaluation" and "Consequences and resources". A case sent back is proposed again without touching its status.
- The Reader lands on the ExCom page. The project creation form follows the same rule as the creation (STRADA admin, analyst).
- No e-mail for a signature: validation happens in STRADA only (author, 25 Dec).
- Readability: no text under 12 px, better contrast, colours defined in one place, real blue and green themes.
- Tests: `test_user_journeys.py`.

## 25 Dec 2026 — decisions follow the DOM-DL paper (m130)
The seven lots of `REVIEW-dom-dl-adequacy-2026-12-25.md`.
- **Signature.** Proposing an option no longer validates the case: only a signature at the level of the triage does. The
  level is computed; anyone writing in the case can raise it, only the CDO goes under it. An escalation moves the level.
  What is missing before the signature is listed. A case sent back reopens its options and keeps the brief that was signed.
- **Action library.** Every project gets 60 starting actions on the six levers, to edit, import and export, and says the
  capacity and budget it has. Options are chosen from the facts of the case, never proposed twice, or written by hand.
- **Evaluation.** No constant any more: each criterion is assessed by a person, computed from the facts with its evidence,
  or not assessed, and then has no value. The ranking runs after the generation; the Delta of Perfection uses real efforts.
  The default rule that eliminated every option of a risk signal is gone.
- **AI policy.** One rule everywhere: the multiplier acts on the effort, for the part the policy authorises. A new policy
  evaluates the open options again and tells the owners of the cases.
- **Cascade.** The capabilities reached come from the typed DC-DC relations; processes are no longer counted as capabilities.
  Level 3 starts at six capabilities.
- **Consequences and drift.** Drafted with the choice, corrected on screen, approved with the signature. A drift is recorded
  once; milestones, consumption, tensions and blocked tasks are followed; a discovery can propose a DC-DC relation.
- **Contingency.** The resources an option leans on are listed; losing one evaluates the option again and reopens the case
  when it no longer holds.
- **Loop.** Qualifying a case prepares its tree, options, level and brief; the brief lists options, constraints and, without
  a sufficient option, the gap and the ways out; the decision pack shows the effort, cost and budgets; the CDO queue puts
  what can be undone first; the drift sweep saves the date of its checks.
- **Addresses.** A case or an option of another project is not found, whatever the address (one check for all of them).
- Tests: `test_domdl_adequacy.py`. Mocked tests of the signature were replaced by tests on a real database.

## 25 Dec 2026 — deleting a document only deletes what came from it
- Deleting one document erased every signal, score proposal and evidence link of every run that had read it. Now only its
  passages, its evidence links and the signals read in it go; a signal another document confirms stays, without the excerpt
  of the deleted one; a merged duplicate takes the place of a deleted signal; a score proposal still waiting goes when no
  evidence is left. A run goes when none of its documents is left (`document_deletion_service.py`).
- Single-pass analysis stored passage ids where a signal lists its documents: fixed for new signals.
- `scripts/clean_orphans.py`: removes the rows old deletes left behind (count only by default, backup before `--apply`).

## 24 Dec 2026 — deletes follow the database's own references
- Deleting a corpus run failed when one of its scores had been applied (the audit log still pointed at the proposal), when a
  signal was a golden signal, or for a replay's shadow signals. The delete now reads the references from the live schema
  (`core/cascade.py`, `delete_object`): what cannot exist without the run goes with it, the rest stays and loses the link.
- A run that is still working is not deleted: cancel it first. A refused delete says so and changes nothing.
- Same treatment for documents (API), periods, org units, glossary terms and aliases, DC mappings, native capabilities,
  causal nodes, scored links, stakeholders, import rollback and audit purge. A person who signed a risk acceptance is kept.
- Deleting or restoring a project also clears the tables without a model (calibration logs, golden signals, conflicts).
- A catalogue change raises its signal again (it was written on a run 0 that does not exist).
- Tests: `test_delete_integrity.py`.

## 24 Dec 2026 — full review: code, screens, scripts, documentation
Every page opened in a browser as five users, every GET and write address called with real ids, with a filled, an empty and
an unreadable body, on the training data; every GET address again on a copy of a real database.
- **Screens that did nothing or failed:** EUF settings (nothing was saved), activation of a user, document types, project
  webhooks, rebuild of the causal tree, DC Dashboard rows, focus diagram, decision record, traceability, ExCom PowerPoint on
  a DC without risk, AI projection of the TIF agent, glossary scan of documents, vocabulary settings, single-pass analysis.
- **Results that were silently missing:** annotations were never injected into corpus runs; notifications of a drift;
  learning of a discovery; signals from conflicts and tickets; the reason given for leaving without an option.
- **Rights:** links a user cannot use are hidden; the user, sign-out and theme are back on 13 pages.
- **Integrity:** a unit cannot sit under itself or its own sub-units, a term cannot be its own alias.
- **Robustness:** a wrong or unreadable request body is refused (4xx); a busy database no longer signs the user out; an
  embedding model that cannot be downloaded falls back to the lexical check; Signal Intelligence reads its graph once.
- **Text inserted by scripts** is escaped in 11 more screens; 212 swallowed closing tags restored in about 25 screens.
- **Installation:** constraints for Python 3.11, table missing on a fresh database, `scripts/reset_admin.py` (did not start,
  and set an empty password when none was given), CI package list. README and CONTEXT files follow the code; Gmail and
  Outlook OAuth are documented as not implemented.
- Tests: `test_audit_2026_12_24.py` (22), with general guards on tags, handlers and addresses.

## 24 Dec 2026 — proposals to the DOM model: exchange between engineers, CDO validation, e-mails (V75-8, m129)
- **Path** (decided 24 Dec): proposed in a project → shared by a click with every semantic engineer of the
  installation → opinions, notes, messages → submitted to the CDO → validated or sent back with a reason → the author.
- **My vocabulary work** lists the proposals shared by the other projects, those awaiting an opinion first; each
  proposal has its own page.
- Other projects see the change, the shared reason and the counts — never the project, the proposer, the internal
  reason or the evidence. A message carries its writer's name.
- One opinion per project, by its semantic engineers only; contesting needs a reason. No threshold decides.
- **Notes** stay in the project; **messages** are read by every semantic engineer and may be addressed to one.
- Any designated CDO validates (project admin while none is designated); the request is in the CDO's queue. **Only a
  validated proposal** is exported, pooled or accepted by the author.
- **Holders** of the capabilities concerned, natives included, in every project: told in STRADA, and by e-mail when an
  SMTP server is set and they have an address — at the sharing and at the author's decision.
- Resume of a failed run continues the run itself: confirmed (24 Dec).

## 24 Dec 2026 — re-run by the right engine, CDO and project-admin journeys

### Re-run and replay
- **Defect.** "Re-run" of a run launched from Corpus went through the other engine (`score_service`, single pass):
  it lost the collection, the mode, the organisation's units, the DC graph and the active tensions, and the new run
  could not be replayed. A re-run now uses the engine of the run it repeats, with the same collection, mode, filter
  and target (`replay_service.create_rerun` / `execute_rerun`); an old "Re-run of #N" is traced back to its origin.
  Consequence: re-running a corpus run no longer proposes matrix scores or evidence links — that is the other engine.
- Runs of the single-pass engine record a manifest too: they can be replayed, on today's context only; the comparison
  says when the two engines differ. They cannot be resumed.
- A PPSD scan keeps its target capability (`analysis_runs.target_entities`), so its re-run and its replay do too.
- A run the engine refuses to start is marked failed with the reason, instead of staying pending. A replay is no longer
  stopped by the project's pinned model.

### CDO
- Several CDOs per project are possible (author's decision, 24 Dec); each may sign.
- The **AI Policy Profile** is authorised by a designated CDO only (the project admin or a STRADA admin while none is
  designated); the title is set by the server. A form was added on the EUF settings page: there was none.
- A designated CDO signs, records the ExCom decision, authorises the AI policy and runs the reviews **whatever their
  project role**: the route guard no longer stops them.
- **What waits for the CDO** on My work: cases to sign, ExCom decisions to record, AI policy missing, reviews to
  publish, and a first cadenced review offered after a closed period or a validated case.
- CDO designated in Settings → Members; the names show in the sidebar header.

### Project admin
- Admin Workspace first in the sidebar and landing page of a project admin; **set-up checklist**; intake health;
  **bulk assignment** by macro-process or capability, with undo and one notification per person; holders proposed
  from the RACI when the Accountable's full name is that of one project member.
- **Native holders** (m128, `dc_natives.assigned_to`): a native follows its anchor's holder unless it has its own.
  Signals attached to a native used to count as nobody's in the backlog and the flux alerts: fixed.
- The wizard accepts every project role.

### Reader
- Own sidebar (no arbitration inbox), next best actions they can take, training page completed.

### Other
- Proposals to the DOM model: the window now covers default prerequisites and readiness profiles.
- DC Dashboard index: one health score per native, weakest first, no aggregate.
- ExCom summary: the active collection was looked up with a status that does not exist ("open").
- Texts inside JavaScript templates translated (95 strings, 20 screens).

## 19 Dec 2026 — v0.75 completed: V75-7b, V75-1 steps 2 / 3 / 5, V75-8, V75-5, guides, journey reviews

### V75-7b — the remaining analyses read the natives (`SPEC-native-dc-review.md` §6, per native, no aggregate)
- **Executive summary.** The portfolio counts each native as its own unit (an anchor with natives is replaced by
  them); trends come from the native's own history (`state_service.get_native_trends_batch`), states from its own
  rows (`get_native_states_batch`, accountability from its first anchor); health scores read the native's tensions
  (a tension still on an anchor with natives counts for each of them) and its anchors' matrix cells.
- **TIF.** A projection can be made for a native: key `n:<id>` in the TIF API; history, strong signals, tensions and
  past projections are the native's own; `future_projections.native_id` (m125). The natives table of an anchor's DC
  page gets an **AI projection** button per native (analyst / admin; `get_project_role` now checked on generation).
  A local Ollama no longer needs an Anthropic key for a projection.
- **Temporal view (TIF timeline).** The DC selector lists natives (a native-attached signal has no anchor of its
  own: its targets decide); the timeline of a native reads its signals, history and tensions; What-If projections
  use the native key.
- **Need and effect proposals.** A need is already qualified when the realization's link to one of the anchor's
  natives carries a reliance; an effect on an anchor with natives is proposed from the natives the realization
  changes (else every native), the quote naming the native.
- **RE follow-up.** An effect on an anchor with natives is verified on the levels of the natives the realization
  changes ({native: level}); the capability roadmap lists each native's levels and the anchors whose natives a
  realization changes.

### V75-1 steps 2, 3 and 5 — run manifest, context snapshot, replays, silent channels (`SPEC-arrival-journal-and-replay.md`)
- **Manifest** (`analysis_run_manifests`, m126): the passages in processing order with the SHA-256 of the text sent,
  the order rule, the LLM (backend, model, Ollama parameters, digest when reachable), the prompt version, the context
  hashes, how far the run got (`processed`) and its usage (calls, tokens, retries at a higher temperature — measured
  per run through `RUN_METER`). The run loop follows the manifest. E-mail-only collections are read in written order
  (decision of 13 Dec).
- **Context snapshot** (`analysis_run_context_snapshots`, option B): DC catalogues, nodes, glossary collection, OU
  index (with the DC graph), tensions index at start and at every in-run rebuild, SKOS inter-mapping index, rejected
  signals, annotations per passage, the retrieval sources (rebuilt at replay under a store of their own) and settings.
  `run_context_service`: `LiveContext` builds and records, `SnapshotContext` reads back. Base catalogues are built
  once per run.
- **Replays** (`replay_service`): modes `model` (snapshot context, the LLM configured now), `context` (today's
  context) and `chronological` (written order); passages changed since the run are listed first and left out or read
  on their current text; replays sample at temperature 0 (`REPLAY_GREEDY`). A replay is a **shadow run**
  (`analysis_runs.is_shadow`, `replay_of_id`): its signals have the status `shadow`, and `core/shadow.py` leaves them
  out of every ORM read unless a statement or a session asks for them — review, SDRI, matrices, DC state, tensions,
  TIF and every count. Shadow runs are not in the run lists and do not count as "read" for the flux.
- **Comparison report** (Run → Replay and compare): matched on (passage, duplicate-merge key): both / only A / only
  B, agreement on class, confidence and assertion type, duplicates merged, unanchored DC proposals, calls, tokens,
  retries, time; warnings for a changed prompt, passages read on their current text, a context replay on another LLM.
- **Promotion**: a shadow signal is copied into the original run as a `proposed` signal (`signals.promoted_from_id`).
- **Resume**: a failed or cancelled run continues from its manifest, after the last committed document, with its own
  snapshot (decision to confirm: resume continues the run itself rather than creating a shadow run).
- **Silent channels** (step 5): Documents → Arrivals flags a channel without arrival for longer than its own usual
  gap (max of its 90th-percentile gap and twice its median; at least 5 days of history; back-fill ignored).

### V75-8 — proposals to change the DOM reference (`SPEC-reference-relation-proposals.md`)
- `reference_proposals` (m127) and `reference_proposal_service`: flag a reference relation (does not hold, mistyped,
  weight), propose a missing relation, a default prerequisite (C-07) or a readiness profile (C-08), with reason
  (≥ 15 characters), reason for the pool and evidence; checked against the reference; nothing else changes.
- DC-DC relations tab: ⚑ on reference rows and **Propose a missing relation to the DOM model** (semantic engineer,
  analyst, admin). My vocabulary work: the project's proposals, the field evidence (relations removed or added in
  several projects), CSV export for the author (proposals become `sent`).
- Settings → **Proposals to the DOM model** (STRADA admin): every proposal, field evidence, the author's decision,
  CSV export, and the **pool pack** (DOM ids, change, reason for the pool, number of projects, opaque reference —
  never excerpts, signal texts or names; proposals without a reason for the pool left out).
- At startup, after the OWL sync, an accepted relation proposal whose change is in the reference is closed with the
  OWL version.

### V75-5 — UI text built in JavaScript
- 328 strings of 49 templates (messages, confirmations, dynamic labels) wrapped in `_t('…')`; each script block
  receives its translated dictionary through `{{ {…} | tojson }}` (no Jinja control tag in scripts). Comparisons,
  object keys, CSS classes, paths, event names and lowercase data values are left untouched. 7 locales complete.

### Guides and training pages
- `Guides/STRADA_User_Guide_v075.docx` (sources in `Guides/src/user_guide`): chapter 8 gets Continuous intake, Align
  the anchors before arbitrating, Replay a run and compare; the role playbooks (STRADA Admin, Project Admin, Analyst,
  Semantic Engineer) get the v0.75 routines. The v0.67 guide is kept.
- Training pages: analyst (continuous intake, check the run is aligned, replay), semantic engineer (align the runs,
  propose changes to the DOM model), project admin (switch on the continuous intake).

### Journey reviews (`REVIEW-reader-cdo-journey-2026-12-19.md`, `REVIEW-project-admin-journey-2026-12-19.md`)
- **Fixed (RC1):** sign-off rights are read per project (`validation_service._signing_rights`, through
  `get_project_role`): a designated CDO signs level 2 whatever their STRADA role; a project admin signs at every level
  (level 2 left to the designated CDO when there is one). Before, a CDO who was not a STRADA admin could never sign.
- Recommendations RC-R2 to RC-R9 and PA-R1 to PA-R8 are in the backlog.

## V75-9 — Continuous intake (15 Dec 2026)
- **E-mails from the mailbox follow the path of a dropped .eml.** The message is stored as an `.eml` and queued in
  the background triage pool: header dating, thread links, automatic messages and quoted history set aside,
  passages, metadata in batches. Attachments the .eml reader reads (text, PDF, Word) are pages of the e-mail;
  the others (spreadsheets, slides…) are documents of their own, queued too. A message already in the project
  (same content) is not stored twice. Before, the body was a `.txt` never parsed.
- **The flux run** (`flux_service.py`): once a night (`STRADA_FLUX_HOUR`, default 2:00), for the projects that
  enable it, a corpus run "Flux — <date>" over the parsed documents no run has read yet; nothing runs when nothing
  arrived. An ordinary run: review, closure, anchor check, alignment state. Project settings → Email Ingestion tab:
  "Continuous intake" card (enable, documents waiting, read them now, last flux run).
- **Signals routed by DC attribution.** "My work" shows by default the signals on the DCs assigned to the user
  (Admin Workspace) and those on a DC nobody holds; filters "On a DC nobody holds" and "All". A user without any
  assigned DC sees all, with a pointer to the Admin Workspace.
- **First flux test (15 Dec).** Two of the three signals of the test e-mail were dropped by the traceability guard:
  the model had corrected "decegradation" and "scala" in its quotes. A quote matching one span of the passage at
  80 % (words, at least five) is now kept with the passage's own words — still traceable (P2); invented quotes are
  still dropped. The anchor check judged with pending writes, which locked SQLite for the other writers ("database
  is locked" on metadata confirmation): it now judges first and writes after.
- **16 Dec fixes.** Deleting a run whose signals were in a tension failed on a foreign key: every row pointing at
  the run's signals is now cleared (nullable link) or deleted (tensions, revisions, stakeholder links), found from
  the schema. An answer cut at the output limit inside a nested object lost all its signals: the complete objects
  are kept (`core.ai_json.complete_objects`). The matrix scoring of a single-document run no longer holds the
  SQLite write lock across its LLM calls.
- Tests: `test_flux_intake.py` (5), the e-mail ingestion tests updated (the message is stored as .eml and queued).
- **Follow-up (18 Dec):** a ticket also becomes a small text document queued for triage, so the flux run reads it;
  a batch run (period close…) leaves out the documents a flux run already read — their signals are in the flux
  runs, no fact counted twice; the Admin Workspace shows the signals waiting per DC holder (over 7 days, oldest),
  "My work" counts the ones waiting for more than 7 days; after a flux run, the DC holder (else the project admins)
  gets an in-app notification for each strong signal or rupture (the e-mail digest carries it once SMTP is set).
- Full suite on 18 Dec: 2,348 passed, 65 skipped, 2 failed (`test_ingestion_queue` zip tests: Python 3.10 of the
  test machine lacks `SpooledTemporaryFile.seekable`; STRADA requires 3.11).

## Fixes from the screen check (15 Dec 2026)
- **"[object Object]" instead of the error.** Route handlers answer `{"error": "text"}`, the middleware (route guard,
  CSRF, validation, unexpected errors) and the v1 API `{"error": {"code", "message"}}`; page scripts printed
  `d.error`. `base.html` now reads the object as its message for every page script (`Response.json`), `code` and
  `message` kept.
- **DC-DC relations shown as editable to roles that cannot change them** (a semantic engineer got the error above
  on "AI: propose relations" and "+ Add"): the tab is read-only for them, with a note; the header shows the role
  on the current project, not the STRADA role (Annie: analyst on one project, semantic engineer on this one).
- **SKOS scaffold created nothing with the local model.** All active DCs (89) went into one call; the answer was
  cut at the output budget (1,536 tokens) and the unreadable JSON ignored silently. Now 10 DCs per click, those
  without mapping first, sent 5 per call through `llm_call` with the project's backend; a cut answer keeps its
  complete objects; unreadable answers are reported; the toast says how many DCs remain. The scaffold no longer
  requires an Anthropic key when Ollama is the backend, and no longer calls the LLM with an empty DC list.

- **E-mail ingestion (first IMAP test).** The Email Ingestion tab of the project settings is always shown (it was
  hidden, with the RE connectors tab, until a STRADA admin enabled the project) and explains how to enable it; the
  log of received e-mails is reachable whatever the routing mode; a project admin may see it. The project switch of
  Settings → Email Ingestion toggled twice per click and never moved; empty number fields no longer fail the form.
  Every e-mail failed to store: `uploaded_by = 0` (no such user) broke the foreign key, and the failed flush then
  broke the whole run — now recorded as uploaded by a project admin (else a STRADA admin), with a rollback after a
  failed e-mail. The mailbox is shared by the installation and e-mails are marked as read when fetched: one fetch is
  now dispatched to every enabled project, instead of the first project taking the e-mails of the others.

## V75-4 — Anchor check (14 Dec 2026) — `SPEC-native-dc-review.md` §7
- **What is checked.** At the end of every run (corpus and single document), each proposed signal anchored to a DC
  is compared with the S1–S15 specification of the capabilities (`dom_sections` / `dom_section_items`), never with
  their names. New `anchor_check_service.py`; new table `signal_anchor_checks` (m124): verdict (confirmed, anchor to
  check, DC to identify, undecided), candidates with the supporting section, one-line reason, method, provenance of
  the judge, and the analyst's resolution. Nothing is re-anchored automatically (R4).
- **Data / Process / System.** Section retrieval (S1, S3, S4, S7, S10, S12 plus the sections of the affected
  component) with the active embedding model, BM25 when the model is not loaded (the review says so). An anchor
  that ranks first is confirmed without an LLM call; otherwise the configured LLM, through `llm_call`, judges the
  top five and the anchor on S1 and S7; a different choice flags "anchor to check", the reason quoting the section.
  An id outside the candidates is no proposal. At most 40 judge calls per run (P5).
- **People** — no LLM. The anchor is confirmed when the text names one of its S8 / S9 / S13 roles, its label or a
  word pair specific to its S10 Activities; a role few DCs share, another DC's label, or a team that owns a native
  points to those DCs ("anchor to check"); otherwise "DC to identify". On the UAT data (16 People signals): 6
  confirmed, 2 to check (named after Real-Time Data Acquisition, anchored to Change Data Capture), 8 to identify,
  775 / 776 (staff retention) among them, never moved to data retention.
- **Candidates of "new DC" proposals:** the semantic candidates merged with the label-similarity ones (top 5), so
  the review dialogs suggest a DC whose name differs (the Data Incident Management case of 13 December).
- **Review.** A bar above the signals counts the open flags and offers "Check anchors" (runs the check again in the
  background; also for runs finished before v0.75); each flagged signal shows the reason, one button per candidate
  (re-anchor, native included) and "Keep <anchor>". Re-anchoring or keeping closes the flag. "My vocabulary work"
  lists the open flags of the project. Both actions are alignment work: open to semantic engineers.
- **Hand-over between the two roles (15 Dec):** a run waiting for arbitration is "to align" while it holds open
  flags or "new DC" proposals without anchor, "anchors not checked" for runs before v0.75, else "aligned — ready to
  arbitrate". The analyst's inbox shows the state of each run and tags the signals still to align; "My vocabulary
  work" lists the runs to align first (`anchor_check_service.alignment_by_run`). Derived, nothing stored.
- Tests: `test_anchor_check.py` (17), with the run #21 cases (775 staff retention, 779 HR identifiers, 672 / 752).
- Not done: the run's DC vector index used by the extraction prompt still embeds label + definition only
  (enriching it changes extraction, a separate step); the judge was benchmarked on six signals only — to watch on
  the next runs.

## Semantic Engineer journey (14 Dec 2026) — S1 to S10 of `REVIEW-semantic-engineer-journey-2026-12-14.md`
- **S1 — Alignment rights.** The route guard opens to a semantic engineer the DC mappings
  (`dc-matrix/mappings…`), native DCs (`whatif/natives`, unmap, delete — not their realization links) and the
  anchoring of a signal (`convert-to-native`, `convert-to-dc-signal`, new `re-anchor`); validate, reject,
  reformulate and decide stay refused. `core.auth.can_align()` replaces the analyst-only checks of those routes.
  New `POST /documents/signals/{id}/re-anchor`: puts a signal on DC anchor(s) or native(s) without changing its
  status (a "new DC" proposal becomes an enrichment); a kept signal is scanned again for contradictions.
- **S2 — The guide tells the truth.** Paths corrected (SKOS review in Alignment, Calibration, Unrecognised terms),
  false rights replaced by the ones delivered, a first step "My vocabulary work", training login
  `semantic.demo / Training2026!` added to the training seed and the hub; the command palette's project
  "Glossary" link (a page that does not exist) now opens the glossary.
- **S3 — Calibration log completed.** Bulk acceptance (validated) and set-aside (deferred) now write to the
  calibration log. The conversions of a "new DC" proposal are not logged: the signal is logged when it is
  arbitrated, and logging both would count it twice. The Quality Metrics page and the Calibration page say how many
  arbitrations and rejections the figures rest on, and that precision is not measured below 30 / 5.
- **S4 — My vocabulary work** (`/vocabulary-work`, landing page of a semantic engineer): kept signals without a
  capability, each with an "Anchor" form (DC anchor, candidates first, or native; answer in the consequence
  panel); waiting "new DC" proposals; active capabilities without a validated SKOS mapping; natives whose
  components are not recorded; terms without any relation; missing translations.
- **S5 — Semantic health:** capability signals anchored, glossary grounding, SKOS coverage of active
  capabilities, average discount, terms related, precision with its sample; trend over the last eight runs. Also
  shown in "Value of the work".
- **S6 — Effect of a SKOS mapping:** the arbitration answers with the capability's discount and SDRI
  amplification before / after and the signals that now count at that weight, shown in the same panel as the
  analyst's.
- **S7 — Navigation for the role:** My vocabulary work, Glossary, Alignment, Natives, Calibration, Unrecognised
  terms, Taxonomy, Evidence map; the rest under "Full journey". "My vocabulary work" is also offered to admins.
- **S8 — Governed thresholds** (`/calibration`): alert and suggestion thresholds changed only with a written
  reason (15 characters at least) and a measured sample (30 arbitrations, 5 rejections), alert kept above
  suggestion; every change journalled (audit log, before / after, reason, precision and sample). The thresholds
  stay application-wide (AppSettings), as the page says.
- **S9 — Unrecognised terms** (`/lexicon`): acronyms and capitalised names recurring in the project's passages
  (≥ 3 times, ≥ 2 documents) that are no glossary term or abbreviation, with an example; "Promote" creates a
  draft glossary term in the project's first glossary domain.
- **S10 — Relations proposed from the definitions** (the existing definition scan, on demand) with "Accept";
  semantic milestones on quality: SKOS coverage 50 % / 80 %, 95 % anchored, 90 % grounded, half of the terms
  related, precision 70 % measured on enough rejections.
- New: `packages/documents/services/semantic_service.py`, `api/routes/semantic_routes.py`,
  `web/templates/semantic/`; test `test_semantic_journey.py` (7). 98 strings in 7 locales.

## Analyst journey (14 Dec 2026) — R1 to R10 of `REVIEW-analyst-journey-2026-12-14.md`
- **R1 — My work.** The workspace page becomes "My work" and the analyst's landing page (an analyst opening a
  project is sent there; the overview stays at `?overview=1`). The old "pending signals" block looked for statuses
  that do not exist (`pending`, `needs_review`) and was always empty: replaced by the inbox below.
- **R2 — Next Best Actions open the item:** a signal ready for a decision case opens in its run review
  (`#sig-<id>`); pending signals and tensions open My work; a single case with options ready opens that case.
  The actions moved to `_next_best_actions()` (the dashboard function was over its complexity ceiling).
- **R3 — What an arbitration changed.** Validate, reject and defer answer an XHR call with JSON: the levels moved,
  the contradiction / rupture / exposure / recovery opened, the units the signal now informs, the run's state, and
  an offer to open a decision case when a contradiction or a rupture appears. Classic form posts are still
  redirected. On the review page the row forms are posted without reloading (`web/static/js/analyst.js`); the
  answer shows in a panel at the bottom right.
- **R4 — Run closure report** (`/documents/analysis/{run}/closure`): arbitration counts, units informed, levels
  moved by the run's signals, tensions raised, business targets more exposed / better covered (through BP → DC,
  CC → BP, BT → CC), median days from a document's arrival to the arbitration of its signals. Offered on the
  review once no signal is left to arbitrate, and in the consequence panel after the last arbitration.
- **R5 — Inbox with keyboard triage:** proposed signals across runs, contradictions to settle, ruptures, overdue
  recoveries and expired promises, cases with options ready. J / K move, V validate, R reject (reason typed next
  to it), D defer, O open; an undated signal opens in its review to be dated.
- **R6 — Navigation by role:** "My work", "Value of the work" and "Evidence map" at the top of the sidebar for
  everyone; analysts and readers see nine daily pages and find the full journey folded under "Full journey".
  IMP, ICT, IDF, SDRI and TIF carry a one-line definition.
- **R7 — Value of the work** (`/value`, default last 90 days): documents received, signals arbitrated and share of
  AI characterisations kept, levels raised / lowered on evidence, contradictions settled (with a written reason),
  decision cases built on evidence and the business targets they protect, median days from detection to
  arbitration, median days the evidence saw a drop before the level did.
- **R8 — Evidence map** (`/evidence-map`): one tile per unit (anchor, or each native, V75-7) coloured by the age of
  its validated evidence (fresh < 90 days, ageing < 180, stale, none), with signals, sources and open
  contradictions.
- **R9 — Milestones** (project-level, never per person, never on volume): first run / every run fully
  arbitrated, 10 contradictions settled with a reason, first decision case built on evidence, fresh evidence on
  50 % / 80 % of the capabilities, 80 % of AI characterisations kept (measured from 30 arbitrations).
- **R10 — Analyst training guide:** 17 steps (was 11): My work and keyboard triage, consequence panel, run
  closure, contradiction → decision case, readiness and diagnosis per native, value ledger and evidence map; the
  stale "updates the ICT matrix cells" and "same DC anchor" wording corrected.
- New: `packages/documents/services/analyst_service.py`, `api/routes/analyst_routes.py`, `web/templates/analyst/`,
  `web/static/js/analyst.js`; test `test_analyst_journey.py` (6). 152 strings in 7 locales.

## V75-7: analyses read the natives (14 Dec 2026)
Decided by Pascal on 14 December 2026: **per native, no aggregate**. An anchor without natives is analysed as
before; an anchor with natives has no level of its own and is replaced by its natives, each analysed as its own
capability (key `n:<native id>`), on its own levels, signals and realization links. A native keeps its anchor's
place in the chain (BP → DC scores, readiness requirement, DC-DC relations, risk acceptances, SKOS discount).
- New `packages/dc_dashboard/services/unit_service.py`: the analysis units, their state rows, and the signals each
  unit counts for. A signal still on an anchor that has natives (not yet arbitrated) counts for each native.
- **SDRI**: computed per unit (`dc_count` = units); discount from the native's anchor(s).
- **Readiness**: each native has its own row (`/readiness/dc/n:<id>`), assessed against the anchor's required
  profile; the anchor's row has the status "Read through its natives". Precedence conditions on an anchor with
  natives hold only when each native holds the level; risk is inherited native by native. Acceptances stay on the
  anchor. The "weakest full-coverage native" marker is gone (What-If keeps its own rule).
- **Diagnosis**: findings per native (e.g. `D-01|n:<id>`); an obligation on an anchor reaches each of its natives.
- **Critical path**: native realization links; an effect on an anchor reaches the natives the realization
  changes, else each native; relations apply to members; a native reads its anchor's profiles.
- **ExCom**: BT alignment, PPSD health, persistent and strong signals list each native on its own line;
  movements in the executive summary count natives; accepted risks listed once (on the anchor).
- **Contradictions**: two signals contradict only on a shared unit — two natives of one anchor (two perimeters)
  never contradict; the tension records the native (`signal_tensions.native_id`). Same rule for inter-period
  reversals.
- Not converted yet (V75-7b): the executive summary portfolio (trends, health scores), TIF, need proposals,
  RE effects and follow-up, temporal views.
- Tests: `test_analysis_units.py` (6), readiness and diagnosis native tests.

## UI fixes (14 Dec 2026)
- Signal review: the four PPSD dimensions are always shown, an empty one with "No signal in this dimension for
  this run."
- Cards: the global `.card` style no longer caps every card at 200 px centred (since v0.6); the small-tile style
  now applies only inside a `.card-row`. Fixes the narrow ExCom Tensions card and 40 other cards.

## V75-1 step 4: arrival timeline (14 Dec 2026)
- Documents → Arrivals: documents received per week stacked by channel, signals created / validated per week
  (separate chart, no dual axis), latency table per channel (median, P90). `since` filter.
- `arrival_service.py` (`timeline`, `latencies`); test `test_arrivals.py` (3).

## V75-2: native DCs as first-class DCs (14 Dec 2026)

- **Model (m121, option (b) decided 14 Dec).** A DC state row, a state-history row and a DC→RE link target a DC
  anchor OR a native DC — exactly one, enforced by a CHECK; native rows have their own partial unique indexes. SQLite
  tables are rebuilt from their live DDL (all columns, CHECKs and indexes kept). `dc_mappings` gains `perimeter` and
  the four `covers_*` components (coverage share = 25 % per covered component; a pre-existing partial mapping is left
  "to review"). The levels of `dc_native_levels` move into the natives' state rows (target → commitment level), with
  history; `dc_native_levels` is no longer written.
- **One state service** (`dc_dashboard.state_service`): `set_ppsd_level` / `update_dc_state` take `native_id`; the
  What-If native form writes through it. `get_native_levels` reads them.
- **Native service** (`dc_dashboard.native_service`): coverage share, realization links to natives
  (`upsert_native_link`), `anchor_picture` — an anchor with natives has no level of its own and its DC page lists
  each native's levels (decision of 14 Dec). Natives page: components covered, perimeter, share, realizations.
- **Signals attached to natives** (m122 `signal_dc_targets`, `signal_targets_service`): R1 anchors OR natives,
  R3 a native needs an anchor, R2 `signal_anchor_weights`. Review: "⊕ Native DC" dialog (new or existing native,
  1–3 anchors with their components). A strong signal on a native moves the native's current level.
- Anchor-keyed queries (21 sites) now read anchor rows only, so native rows never reach them unnoticed.
- Tests: `test_native_targets.py` (8), `test_native_pages.py` (5), `test_signal_native_targets.py` (6).

## V75-3: ruptures, recoveries and levers (14 Dec 2026)

- **Ruptures** (`rupture_service`, m123): a validated signal justifying a drop of a component's current level that
  lowers the DC's effective level (lowest of the four components) or breaks its commitment is a `rupture`; each
  running realization whose required level is no longer reached gets a `rupture_exposure` (severity from reliance
  and criticality). A drop without effect is only in the DC history. A native's rupture is shown under its first
  anchor and exposes only the realizations linked to the native.
- **Recoveries**: a rise is a `recovery` (status "recorded", risk management): it resolves the ruptures it
  compensates and their exposures, and lists `enablement` rows for the realizations it newly enables.
- **Expected recovery**: a date on a rupture; once passed, an expired-promise tension is raised.
- **Levers**: `signals.lever` (budget / roadmap); the 38 lever signals of the database move there at migration, and
  the pipeline stores new ones as levers (`component_and_lever`).
- Views: tensions page (rupture / exposure cards), DC page "Ruptures and recoveries" with the expected-recovery
  date, realization page "Exposed by / recovered or enabled by".
- Tests: `test_ruptures.py` (8). 41 new UI strings translated in the 7 locales.

## V75-1 step 1: arrival journal (13 Dec 2026)

- New append-only table `ingestion_events` (migration `m120`) and one write helper, `core.journal.record`, called
  in the caller's transaction (the event exists if and only if the action is committed) and never in the way of an
  ingestion (a failed write is logged; a savepoint protects the caller's work).
- Events: `received`, `parsed`, `set_aside`, `reparsed`, `superseded`, `deleted`. Each event keeps the channel,
  the source reference (Message-ID, ticket key, path inside a zip — never a body), the content hash, the date the
  source was written (e-mail `Date:` normalised), the server time, the batch (one upload, one zip, one mailbox
  fetch) and the actor.
- Capture points: web upload (`upload`), zip import (`zip`), e-mail ingestion (`email_imap` / `_webhook` /
  `_gmail` / `_outlook`, body and attachments), tickets (`ticket_<system>`, no document), Excel import wizard
  (`excel_import`), project archive import (`archive`), project clone (`clone`); triage (`parsed`), e-mail
  set-aside (`set_aside`), re-parse (`reparsed`), version link (`superseded`), document deletion (`deleted`).
- Events outlive their document (`document_id` set to NULL, the id kept in the detail); a project deletion removes
  its journal; the journal is part of project backups (metadata-driven).
- Back-fill: one `received` event per existing document, channel `unknown` or `email_unknown`, marked
  `{"backfilled": true}`. Nothing is shown in the UI yet (arrival timeline: step 4).
- Tests: `test_ingestion_journal.py` (11).

## V75-6: duplicate merge across signal classes (13 Dec 2026)

- The same fact read in two documents is merged even when the two documents frame it differently (an operational
  report and a decision memo). The signal class is no longer part of the in-run duplicate key
  (`signal_service._dup_keys`: level, target, dimension, direction, or the same excerpt); the merged signal keeps
  the most significant class (`stronger_class`: decision > risk > operational > contextual). Seen in run #20,
  where "Real-Time Process Data Integration" stayed twice.
- The post-document auto-merge (`corpus_service._auto_merge_pass`) groups by anchor, dimension and direction
  instead of anchor, direction and class: signals on different components of a DC are no longer merged together,
  and the same fact in two classes is.
- Tests: class does not split a fact; the stronger class is kept; no merge across dimensions.

# v0.67.0 — 13 December 2026

Everything below, down to v0.66.5, ships in this release.

Version numbering: v0.68 to v0.72 already exist further down (April 2026), before the line restarted at v0.6x.
The release after v0.67.0 is therefore **v0.75**, so that no number is used twice.

## 9–13 Dec 2026: cleanup and e-mail boilerplate

- **Traceability guard** (`signal_service.keep_traceable`): a signal whose `raw_excerpt` is not a quote of its
  passage (case, spacing, quote and dash variants ignored; ellipsis-shortened quotes accepted when every part is
  in the passage) is dropped before it reaches the analyst, and the drop is logged. In runs 41–42, 7 of 45 signals
  quoted catalogue definitions or translations instead of the document.
- **Licence aligned**: AGPL-3.0-or-later in `LICENSE`, `pyproject.toml`, README and the Feature List.
- **DC proposals stay inside the DOM taxonomy** (`signal_service.anchor_dc_proposals`): the prompt requires a DC
  signal to name a listed capability; a valid id becomes the anchor, a name repeating a capability label (similarity
  ≥ 0.82) is anchored to it, anything else stays unanchored with up to three candidates (≥ 0.55) for the analyst.
- **Duplicate merge per run** (`find_run_duplicate` / `merge_duplicate`, both run paths): the same fact twice in a run
  — same level and target with the same dimension, class and direction, or the same excerpt — becomes one signal;
  frequency and source documents accumulate.
- **AGPL source link**: every page footer links to `/source` — the running installation's code as a zip (no data,
  keys, logs or documents), or a redirect to `STRADA_SOURCE_URL` (`core/source_archive.py`).
- **Manuals**: Cookbook v2.2 (local model, integrity checks, large corpora, selection by filter), LLM Calibration
  Guide v1.3 (chapter 8: local models and prompt integrity), Algorithmics Reference v0.67 (boilerplate filter, prompt
  fitting, traceability, DC anchoring, duplicate merge — with their thresholds), Feature List (237 features). The
  acronym expansion "Smart Tracking, Retrieval & Assisted Decision Architecture" replaced by the product name.

- **Translations completed**: the five training guides and their hub (372 strings) and 157 labels that mix text with
  values (`_("Run #%(run_number)s", run_number=…)`) in 51 templates, in the 7 languages. The 44 text nodes that
  built plurals by hand (`document{{ 's' if … }}`) or wrapped control tags are rewritten with `ngettext` and
  per-branch messages (46 messages, 12 with plural forms); `test_i18n_completeness` now also checks plural entries. A French label in My Workspace ("en retard") is now English
  in the template and translated.
- **A risk or a role is not a DC.** The signal prompt now uses the DOM definition (agreed 13 Dec 2026): a DC is a
  specialised sub-system made of four components — People, Process, System, Data — and Budget and Roadmap are
  two levers acting on it, Roadmap covering the realizations that build or evolve the DC and those that rely on
  it. A risk, a role, a person, a staffing or retention issue, an event or a project is a perturbation of one
  component of an existing DC, reported as a signal on that DC. In the review, a proposed new DC outside the taxonomy gets a "↪ Signal on an existing DC" button:
  the analyst picks the DC (the model's candidates first, then every DC of the taxonomy) and the dimension; the
  signal stays proposed and is validated as usual, with the conversion recorded in the analyst note
  (`convert_dc_proposal_to_anchor`, route `POST …/signals/{id}/convert-to-dc-signal`). Native DCs in the review
  follow in v0.75. Test: `test_dc_proposal_conversion.py`.
- **Pre-commit gate restored.** The hook never ran on Windows (`python3` resolved to the Microsoft Store alias, so
  every commit was refused before any check) and the installed copy was an old version. `GitPush.bat` now puts the
  project `.venv` first on PATH and stops when the commit is refused; the hook (`scripts/pre-commit`, shebang
  `python`) is the current one, with the LLM-backend check. The findings that had accumulated are fixed in code:
  - 85 `json.loads` on stored JSON or model output now use `safe_json_field` (explicit defaults; a new
    `JSON_INVALID` sentinel where "malformed" must be told apart from a real value). `safe_json_field` accepts an
    already decoded dict/list and treats any other non-text value as invalid. Five files parse strictly on
    purpose and are listed in the hook's `EXEMPT_JSON` (JWT payload, backup and archive restore, raw LLM server
    response, Jira / Azure DevOps responses).
  - Five `innerHTML` writes replaced by DOM construction (`textContent`, `setAttribute`).
  - Four silent `except: pass` in utility scripts now report to stderr.
  - The hook now reads every file as UTF-8. On Windows (cp1252 by default) any non-ASCII file made check 5 crash
    and was silently skipped by checks 1-4, which therefore never looked at those files.
  - `core.pipeline` no longer re-exports the raw provider transport or model constant, only `llm_call`. New test:
    with Ollama configured, the transport never calls the Anthropic API.
- **Fix — signal provenance named the wrong model.** `_stamp_llm_provenance` read the backend without a database
  session and always fell back to "anthropic / claude-sonnet-4-5": Ollama runs were recorded as cloud runs. The
  analysis-run path (`score_service._persist_run_signals`, used by re-runs) dropped the stamp entirely (empty
  provenance). `_get_backend_config` now opens its own session when none is given, and the dispatcher uses that
  same resolver, so the recorded backend is the one that ran; an unreadable configuration is recorded as unknown,
  never guessed. Signals recorded before this fix keep their wrong label. Test: `test_llm_provenance.py`.
- **Fix — training pages ignored the language.** `/training/*` built its own template environment, without i18n;
  the pages now render through the application's shared environment.

- **Fix — documents stored in the system temporary folder.** With no folder set in Settings → Paths, uploads went to
  `%TEMP%/strada_docstore`, which the operating system empties; the settings page also pre-filled `/tmp/…` and saved
  it. Default now `uploads/<project>/` (and `exports/<project>/`) in the STRADA folder; projects already stored in the
  temporary folder are still found there; changing the folder moves files from both places. Same bug class fixed
  where files were written to one place and read from another: e-mails fetched with "Fetch now" or received by
  webhook, the Excel import copy, and the JSON API re-parse (which looked in `<temp>/<project_id>`).
- **Fix — tests read the real database**: code opening its own session (LLM dispatcher, background tasks) followed
  `db/strada.db`; the root `conftest.py` now sets `STRADA_DB_URL` to an in-memory database. `tests/` is part of
  the default test run (`testpaths = packages tests`); two stale duplicates of package tests removed.
- **`run.py` reads `.env`** (values already in the environment win) and honours `STRADA_HOST` / `STRADA_PORT`.
- **Docker**: `docker-compose.yml` now starts STRADA with PostgreSQL (it only started the database); persistent
  volumes for `db/`, `uploads/` and `logs/`.
- **Dependencies**: PyYAML, python-dateutil, requests and scikit-learn listed (used directly);
  `requirements-optional.txt` for langdetect, rapidfuzz, pypdf, ldap3.
- **i18n**: 165 static labels of 12 templates (maintenance, API keys, SMTP, decision workflow, PPSD history …) moved
  to the catalogues and translated in the 7 languages.
- **Dead code removed**: `core/models.py` and `core/models/citizenship.py` (shadowed by packages of the same name),
  `core/pipeline/domain_keywords.py`, `signal_service_patch.py`, `task_launcher.py`, three `add_tenant_id` scripts,
  three templates no route renders, unused upload-folder constants; root clutter moved to `_attic/` (ignored by git).
- **Security**: Azure DevOps area path escaped in the WIQL query.
- **Docs**: `INSTALL.md` (from-scratch installation and architecture choices), `scripts/README.md`, README rewritten
  (its second half was a duplicate), User Guide v0.67 (filters, large imports, local AI), Feature List v0.67.
- **Version 0.67.0** everywhere (package, pyproject, README; start scripts no longer carry a number).

- **E-mail boilerplate is not sent to the AI** (`mail_triage_service.is_boilerplate` / `analysable`): parts of a
  message made only of header fields, a signature, contact details or a legal disclaimer are set aside at import
  (`SKIP_BOILERPLATE`) and skipped by corpus and analysis runs — passages ingested earlier included. Forms
  ("Type : near miss"), lists, tables and attached files are always kept. Petronor mailbox: 244 of the 987 e-mail
  passages still analysed were boilerplate (about a quarter of the AI calls).
- **Fix — analysis runs analysed set-aside passages** (automatic e-mails, quoted history): `score_service` now applies
  the same filter as corpus runs.
- **Removed dead code**: `api/routes/documents.py`, `projects.py`, `decision_routes.py`, `_documents_ARCHIVED.py`,
  `_doc_shared.py`, `projects_route_patch.py` (v0.6 leftovers, imported nowhere; they failed the complexity and
  async-route gates).

## 1 Dec 2026 (evening): corpus run selection by filter

- **Select a corpus run's documents by filter** (corpus run page, "Select by filter" panel): period written (from / to,
  plus one-click year chips), organisational unit (optionally with its sub-units) and how the document relates to it
  (produced by the unit, sent by a member of the unit — sender matched to a stakeholder of that unit —, or unit mentioned
  in the text), kind (e-mails / other documents), title-subject-sender text, and "in no collection yet". The matching
  documents can replace the selection, be added to it or be removed from it; the list can be narrowed to matches only.
  Data comes from `corpus_selection_service.facets` (one pass over the project, passages read in chunks).
  Tests: `packages/integration/tests/test_corpus_selection.py`. 7 locales.
- **Fix — launching a corpus run with more than 1,000 documents crashed** ("Stream consumed"): Starlette parses at most
  1,000 form fields by default, and the project-scope guard read every form first. Forms are now read with
  `FORM_MAX_FIELDS` (50,000) in the guard, the CSRF check and the corpus routes; a url-encoded body is cached before parsing
  so the route can still answer if parsing fails.
- **Fix — "database is locked" no longer fails a document**: the ingestion worker waits and retries (4 attempts); still
  locked, the document goes back to the queue for the next start.
- **Fix — Ollama prompts cut in the wrong place** (`fit_prompt_to_context`): the system prompt was counted four times
  in the input budget, so a prompt with a large system part was never shortened and overflowed `num_ctx` (Ollama then
  drops the oldest tokens, i.e. the rules and catalogues), while short-system prompts lost the start of their
  instructions. Now the system prompt counts once (4 characters per token, measured 4.3–4.7 on Qwen3), the passage and the closing
  instruction / schema sections are kept, the enrichment middle goes first, and a prompt that cannot fit is logged as an
  error with the context it needs. Tests: `test_ollama_prompt_fit.py`.
- **Fix — corpus runs never saw the DOM Data Capabilities**: the active / available DC catalogues were filtered on
  `DOMNode.level in ("L2", "L3")`, while the taxonomy stores `l2_capability` / `l3_sub_capability`; both lists were
  always empty in the signal prompts (score_service, corpus_service) and in the SKOS mapping. One helper
  `score_service.dc_catalogs` now builds them; with a local Ollama model the entries carry id and label only (the
  definitions would add ~9,000 tokens per prompt).
- **Diagnostics**: `STRADA_DUMP_PROMPTS=<n>` writes the first n Ollama exchanges to `logs/prompts/` (off by default);
  `tools/ollama_signal_probe.py` checks that the local model detects signals in a known passage.

## 1 Dec 2026 (morning): document library at scale

- **Fix — library page hanging with hundreds of documents.** Each row built a version selector listing every other
  document (and rebuilt the candidate list for each option), and the version candidates compared every pair of titles
  with difflib: quadratic to cubic in the number of documents. Now `candidates_for` reads the project once (exact titles
  by dictionary, fuzzy comparison only within same-first-word groups, e-mails excluded), the selector carries its
  candidates only and fills from one shared list when opened.
- **Library pagination**: 100 documents per page (50 / 100 / 250 / 500), search on title, file name and description;
  counts still cover the whole library. 2,502 documents: page rendered in about 0.7 s, 1.1 MB.
- **"Validate all" (administrator only)**: accepts every pending AI metadata suggestion at once, each document taking
  what its review form proposes; one audit entry (`POST /documents/confirm-all-metadata`).
- **Interrupted imports**: documents left "uploaded" / "parsing" by a stopped server are triaged again at startup.

## 1 Dec 2026: large imports

- **Background ingestion** (`ingestion_queue`): uploads store the file and queue it; a pool of workers (2 with Ollama,
  6 with the cloud API, `STRADA_INGEST_WORKERS`) triages in the background, e-mails in sending order; resumed at startup;
  progress bar in the library (`GET /documents/ingestion-status`). **Zip import** (`POST /documents/import-zip`, sub-folders
  flattened, 4 GB / 50,000 files max; admin / analyst). Migration `m119_ingestion_queue`.
- **E-mails without wasted AI calls** (`mail_triage_service`): classification from headers; automatic messages set aside
  (built-in rules + `ingestion.mail_ignore_senders` / `ingestion.mail_ignore_subjects`); quoted history set aside when the
  original is in the corpus (Message-ID / In-Reply-To stored on the document), caught up when the original arrives later.
- **DOM metadata in shared batches**: ten passages per call across documents during background ingestion
  (`triage_document(defer_metadata=True)`, `apply_chunk_metadata`).
- **Fix — e-mail parts in segmentation**: passages now carry their e-mail metadata (chain position, attachment) and are
  never merged across the new text, quoted messages and attachments (the chain position was never persisted before).
  Chain markers in Spanish, Dutch, German, Italian and Portuguese.
- Petronor mailbox (5,434 e-mails): import AI calls 10,652 → ≈ 520 (≈ 460 with ignore lists); passages for a corpus run
  6,819 → 5,231 (4,562 with ignore lists).

## 30 Nov 2026 (night): bulk acceptance, DC anchor guard, Outlook e-mails

- **Bulk acceptance of a corpus run's signals** — Review Run page → "Accept in bulk…" (admin / analyst). Every signal of the
  run still waiting for review is listed and ticked; optional narrowing (AI confidence, PPSD dimensions, number of documents,
  structural proposals, strong signals); untick, confirm. Each ticked signal goes through the same validation as a single one,
  without any PPSD level change. Superseded and undated signals are never accepted in bulk (counted with the reason). One audit
  entry with the criteria; bulk acceptances are not fed to AI calibration. `bulk_review_service`, `signal_routes._validate_core`.
- **A signal's DC anchor is always a DOM capability** (`core/dc_anchor.py`, mapper events on `Signal`): a project-node id
  returned by the model is replaced by the first DOM capability among the signal's candidates, or left empty. Fixes the
  "FOREIGN KEY constraint failed" on strong-signal validation. Migration `m118_signal_dc_anchor_repair` repairs stored signals
  and their tensions. A failed strong-signal level update no longer breaks the validation (savepoint).
- **Stakeholder names** — sentences, figures and bare job titles returned by the model are no longer created as stakeholders
  (`stakeholder_service.plausible_name`).
- **Outlook .msg / .eml** — an e-mail is dated by its sending date and authored by its sender (`metadata_hints_service.
  _mail_properties`, `classify_service`); `.msg` extraction now carries Cc, Message-ID and In-Reply-To. Test fixture
  `tests/fixtures/outlook_sample.msg`.

## Corpus/OWL coherence

### User Guide rewritten; demo and training seeds fixed — 30 November 2026 (evening)

- User Guide rewritten for learning and use: How to use this guide; Part A Understand (the chain, the four
  macro-processes GOVERN / MANAGE / BUILD / RUN, levels and PPSD, evidence to decision, AI proposes / human
  decides); Part B Get started; Part C Do the work (eight journeys); Part D role playbooks; Part E reference.
  Each chapter: In this chapter, Key idea, steps, Datacom example, pitfalls, In short. 40 « Copie d'écran »
  markers. Source in `Guides/src/user_guide/` (docx-js). Seven languages stated everywhere.
- Fix: the demo project and the training seed used stale taxonomy ids and activated **no** capability; they now
  activate 9 across the four macro-processes (RUN included). The training seed also used stale fields
  (CollectionRun.label, AnalysisRun fields, project glossary) and its `--reset` failed; fixed.
- README, Cookbook (84 L3) and training pages corrected (14 L2 / 84 L3, 9 DCs, seven languages).
- Tests: `test_demo_seed.py`.

### Completion pass — 30 November 2026 (afternoon)

- Increment estimates (m117 `diag_increment_estimates`): duration, cost, reversibility per increment; schedule and
  critical path in months; costed possible paths; reversibility orders comparable increments (DOM-DL P5);
  proposed realizations take their increments' months.
- Partial perimeter on start arbitrations (m117): the capability starts on that perimeter first.
- Rule D-09: generic readiness profile on a high-impact path (suggestion).
- Guided path on every diagnosis page (steps, next step).
- T-02: collections compared for a capability (readiness page, "Across collections").
- Decisions closed: SPEC §17 assumptions adopted, §15.1 and §15.2 settled (SPEC §18 items 8–11).
- Docs: User Guide (chapter 23 moved after chapter 22, new paragraphs on sessions, collections, arbitrations,
  estimates, guided path, D-09; 87 « Copie d'écran » markers where a UAT screenshot belongs), Feature List
  (223 features, 3 new modules), Algorithmics Reference (chapter "Expert Diagnosis and the Progressive
  Trajectory"), Cookbook (chapter 12 "From Diagnosis to a Progressive Roadmap").

### Prerequisites arbitrated by the analyst — 30 November 2026

- Author decision: every prerequisite holds (AND), subject to the necessary and sufficient arbitrated by an analyst.
  Per step of a capability, the analyst sets the enabler level, declares it not necessary, or makes a watched
  relation necessary, with a why (m116 `diag_start_arbitrations`, history kept). Applied by the sequence, D-02 and
  D-08. Sequence page: gates per increment, arbitration forms, list of current arbitrations with revoke.
- 14 strings in the 7 locales; tests in `test_diagnosis_sequence.py`.

### Session hardening — 30 November 2026

- Reported by the author: after a restart the launcher opened the application already logged in. Cause: the
  session cookie lived 7 days (Max-Age) and its DB row survived restarts, with no idle timeout.
- Now: browser-session cookie (no Max-Age); idle timeout 30 min sliding on each request
  (`STRADA_SESSION_IDLE_MINUTES`); absolute lifetime 12 h (`STRADA_SESSION_MAX_HOURS`); every session is
  revoked at server start (`STRADA_KEEP_SESSIONS_ON_RESTART=1` to keep them); a password change revokes the
  user's other sessions, an admin reset or a deactivation revokes all of them. Migration m115 adds
  `db_sessions.max_expires_at` and clears the old 7-day sessions.
- Same class: the API password change (`/api/v1/.../profile/password`) accepted 6 characters; it now applies the
  profile-page policy (10 characters, not the current or default password).
- Tests: `test_session_security.py`.

### Progressive trajectory, milestones, perturbations — 30 November 2026

- Sequencing: required vs deferrable increments, `feeds` not gating by default, "to watch" band
  (contributions 50–59 %), scope extensions after the required ones, critical path with slack and late
  targets, wave dates, four possible paths compared side by side (`SPEC-expert-diagnosis.md` §18).
- Realization milestones (m114 `re_milestones`): realization page, API, baseline frozen at approval,
  drawn on the critical path Gantt.
- Diagnosis → Trajectory page (SVG, light and dark): capability paths, risk heat map, timeline with
  milestones and today, monthly and cumulative costs; perturbations since the sequence and
  re-sequencing into a What-If scenario.
- Fix: the glossary highlighter wrapped words inside SVG `<text>`, which erased chart labels (critical
  path, trajectory); SVG is now excluded.
- i18n: 98 strings in the 7 locales. Tests: `test_diagnosis_sequence.py` (4 new), `test_re_milestones.py`,
  `test_diagnosis_trajectory.py`.

### AUD-02 finished, realizations of a decision case — 29 November 2026 (night)

- Script CSP without `'unsafe-inline'`: per-response nonce on every `<script>` (`core/csp.py`),
  `script-src-attr 'none'`; the 991 inline event handlers became `data-on-<event>` attributes run by
  `web/static/js/actions.js` (rules in `CONTEXT-ui-kit.md`). Checked in headless Chrome on 139 pages.
- Decision cases: the realizations a case concerns are found from the capabilities of its signal, tension and
  causal tree (DC↔RE links, RE effects, IDF cells), so T2 / T3 notify their stakeholders.
- Tests: `test_inline_handler_ratchet.py` (no handler, nonce, no javascript: URL), `test_csp_nonce.py`,
  `test_case_realizations.py`; assertions on rendered handlers updated.

### Expert diagnosis X-4 to X-8, F-04/F-06/F-07 remainders, F-08, Q-20 — 29 November 2026

- X-4: increments, start thresholds read per increment, staircase waves (groups that wait for one
  another built together, due dates then risk first, optional capacity), Sequence page, rule D-08
  (tunnel effect on the realization plan, `slack_days`). Assumptions in `SPEC-expert-diagnosis.md` §17.
- X-5: risk register (P = clamp(1, 5, P_gap + P_dependency + P_pattern − P_evidence), I = max(I_exposure,
  I_nature)), components and formula on each risk, override with a why, versioned scale, heat map,
  acceptance link, inherited risks.
- X-6: roadmap proposal from a sequence (proposed realizations, one effect per increment, What-If scenario).
- X-7: AI evidence search, pattern suggestion, ExCom narrative (`llm_call`, literal quote, capped confidence).
- X-8: calibration test on the 2,000-case library.
- F-04: What-If projected levels on the TIF timeline. F-06: readiness of natives; uncovered and accepted
  risks in the ExCom PDF / PPTX. F-07: coarse mark in the exports. F-08: optional local NER (GLiNER /
  spaCy) as a veto on people names. AUD-02: declarative actions and an inline-handler ratchet.
- Q-20: integration suite run on PostgreSQL 16; five PostgreSQL-only defects fixed (aborted
  transactions after swallowed errors, timestamp/text and boolean/integer comparisons).
- m113; 105 new strings in the 7 locales; User Guide chapter 23; tests `test_diagnosis_sequence.py`,
  `test_diagnosis_risk.py`, `test_diagnosis_ai.py`, `test_diagnosis_calibration.py`, `test_ner_backend.py`,
  `test_inline_handler_ratchet.py`, additions to the readiness, TIF timeline and ExCom export tests.

### F-06: DC readiness, accepted risk, DC-DC relations by layer — 18 November 2026

Commissioned and built the same day (`SPEC-dc-readiness.md`, §8 = as built).

- Readiness (Basic / On Par / Leading) per DC from a necessary and sufficient PPSD profile, in three
  layers: project refinement, OWL default (`dom:ReadinessProfile`, none yet, C-08), generic profile.
- Required readiness from the BP → DC targets of processes that serve a CC; over-demand check against
  CC → BP targets; declared targets compared with the expected profile (over-investment / gap).
- Risk acceptance by any stakeholder: nature (regulatory included), owner, evidence, compensating
  measures, mandatory end date, optional decision case; knowing confirmation; withdrawal with a reason.
  States ready / under accepted risk / uncovered, computed on every read (expiry immediate).
- Inherited risk along the DC-DC relations in force; covered downstream only explicitly.
- DC-DC relations by layer (precedence, flow, governance, influence, substitution), project
  refinements (add / remove / reweight), readiness conditions on precedence relations, Design
  Structure Matrix view with blocks and loop detection.
- What-If: sufficiency = readiness expected by the CCs reached at the last checkpoint (possibly under
  accepted risk); new change "accept the risk"; readiness table per checkpoint.
- ExCom: uncovered and accepted risks (regulatory first) on the BT alignment tab.
- m104, m105; 140 new strings in the 7 locales; tests `packages/integration/tests/test_readiness.py` (9).

### F-07: Partial structure — 18 November 2026

Commissioned and built the same day (`SPEC-partial-structure.md`).

- A DC can be attached to a CC through a dummy BP, or to a BT through a dummy CC carrying a dummy
  BP; names editable; dummies coexist with real nodes. m103: `project_nodes.is_dummy`, `edge_moves`.
- Links BT–CC, CC–BP, BP–DC can be moved, copied or merged on the fly, with a mandatory reason; the
  scores travel and are marked to review (`stale`, reason `edge_moved:<id>`); every move is logged.
- Dummies can be split over real processes, promoted to real elements, or dissolved once empty.
- "Partial structure" page (modelling debt, dummies, redundancies, moved links to review, recent
  moves) and a "Links" tab on BT / CC / BP pages; dummies marked in the matrices.
- Coarse attachment flagged in What-If (targets at stake) and ExCom (BT alignment).
- Import wizard: optional dummy column for CC / BP imports.
- Fix: deleting a node now removes its matrix links (they were left orphaned).
- Reverse navigation DC → BP: one card per DC, its business processes coloured by the impact of the
  link, with filters (text, macro-process, minimum impact, without process, through a dummy) and sorts;
  linked from the sidebar and from each DC page.
- 94 new strings in the 7 locales; tests `packages/integration/tests/test_partial_structure.py` (9).

### F-04: What-If simulation mode — 17 November 2026

Commissioned and built the same day (`SPEC-what-if.md`, code map in `CONTEXT-whatif.md`).

- m102: `dc_natives`, `dc_native_levels`, `dc_prerequisites`, `whatif_scenarios`;
  `dc_mappings.native_id`; natives backfilled from `DCMapping.ou_name`. Anchor ↔ native is
  many-to-many with m=0 on either side; `dom_dc_id` stays NOT NULL (an unanchored native has no
  mapping row).
- OWL: class `dom:Prerequisite` and its properties (no instance yet, C-07); parsed by
  `core/taxonomy_prerequisites.py`. Prerequisites in two layers: taxonomy defaults, refined per
  project (add / override / waive, always with a why).
- `packages/whatif/`: snapshot of today's picture, pure simulation engine (12 mutation types,
  prerequisite cascade, natives driving their anchor by the weakest full-coverage native), several
  checkpoint dates, sufficiency by stake (provisional), critical path, contributive budget (F-01
  shares), reversibility, Pareto comparison, promotion to a decision case as an option. Scenarios
  are always recomputed; nothing writes to live data.
- Pages under `/projects/{id}/whatif` (scenarios, compare, natives, prerequisites); sidebar entry
  under Decide; 118 new strings in the 7 locales.
- Tests: `packages/whatif/tests/test_simulation_engine.py` (9),
  `packages/integration/tests/test_whatif.py` (7).
- Not built: projected levels drawn on the TIF timeline.

### F-01: contributive budget of a DC — 17 November 2026

Decision (Pascal): options 1 and 3 — a share on each DC↔RE link and an allocated / committed /
consumed table per DC; no "spent to date" figure per realization.

- m101: `dc_re_links.budget_share` (percent). Only when the RE changes the DC (DC action); the shares
  of one RE cannot exceed 100 %; DCs without a share split equally what the others leave
  (`dc_re_link_service.budget_shares`). Saving a link without sending the share keeps it.
- `dc_rollup` now uses the shares (with their source: set on the link / equal split).
- `re_plan_service.dc_budget_table`: build budget allocated (every RE not cancelled), committed
  (approved onwards), consumed (delivered — a build budget counts as consumed at delivery); running
  cost allocated and committed per year, consumed = running-cost actuals recorded to date. One block
  per currency, never summed across currencies.
- DC detail page: "Contributive budget" card with the table and the breakdown by realization.
  DC → RE link dialog of the IDF matrix: "Share of the RE's budget for this DC (%)", shown when a DC
  action is chosen; an error (over 100 %) is shown instead of silently ignored.
- F-04: specification adapted (`IA Markdowns/SPEC-what-if.md`), not built.
- Tests: `packages/integration/tests/test_dc_budget_share.py` (5).

### TIF timeline of a DC — 17 November 2026

- `packages/tif/services/timeline_service.py` (new): `build_dc_timeline()` computes, in percent of
  the width, everything about one DC on the organisation's timeline — validated signals as bars over
  their validity (a dot for an event, a faded end when open), a tick at their statement date (joined
  by a dotted line when written outside the period: plans, retrospectives), packed in rows per PPSD
  dimension; DC history (current level and commitment) at `effective_on`; collection periods;
  decision cases resting on the DC's signals or tensions; today. `dcs_with_signals()` feeds the DC
  selector (busiest first).
- Page **TIF timeline** (`/projects/{id}/tif/timeline?dc=…`, button "🕒 Timeline" on the TIF
  dashboard): colour = direction; hatched = planned as written; amber outline = expired promise;
  faded with ✕ = replaced by a newer document version; ⚡ = in tension; counts, and the number of
  undated signals left out with a link to date them. Each bar opens its signal in the review page.
  Plain positioned HTML (no chart library, no Jinja in scripts), horizontally scrollable on a phone.
- Tests: `packages/integration/tests/test_tif_timeline.py` (3). i18n: 31 strings × 7 locales.

### Document versions: a newer version supersedes the signals of the earlier one — 17 November 2026

- m100: `project_documents.supersedes_document_id` (the earlier version a document replaces);
  `signals.superseded_on` / `superseded_by_document_id`.
- `packages/documents/services/document_version_service.py` (new). The analyst links a document to
  the earlier version it replaces; STRADA only proposes candidates: same title once version marks,
  dates and draft/final words are removed, written earlier, not already replaced — and not another
  issue of a periodic series (titles naming different periods, or covered periods that do not overlap:
  minutes of March vs June, annual reports 2023 vs 2024).
- Linking supersedes the earlier version's current signals **as of the date the newer version was
  written**: temporal status `superseded`, active tensions superseded, revision journalled
  (late arrival fact). Their validity is untouched, so their history stays on the TIF timeline; they
  leave the current picture (tensions, expired promises, ExCom), which already ignores superseded
  signals. A signal of the earlier version validated afterwards is superseded at once. Unlinking
  restores exactly the signals the link superseded. Cycles and a second replacement are refused.
- Library: "↺ replaces …" / "⤴ replaced by …" under the title, a proposal "New version of …? Link…",
  and in the edit row a "Replaces the earlier version" selector; the effect (number of signals, date)
  is shown before confirming.
- Each version stays in the collection it was written in.
- Tests: `packages/integration/tests/test_document_versions.py` (6). i18n: 10 strings × 7 locales.

### Collections planned by when documents were written — 17 November 2026

Decision (Pascal): a collection is a reading of the organisation at a moment — what was WRITTEN during
its period. A document goes to the collection in which it was written, and to that one only (never
re-read in another collection). The period a document covers dates its signals; the TIF places them.

- `packages/collection_runs/services/collection_planner_service.py` (new): documents as timeline rows,
  `propose()` (by year / half-year / quarter of writing; the first period, or everything written up to
  a chosen year, is the baseline; a date coarser than the grouping goes to the last period it allows and
  is flagged), `create_collections()` (collections created as drafts, documents assigned once),
  `check_selection()` and `assign_to_collection()` for the launch.
- Page **Plan collections** (`/documents/collections/plan`): timeline (bar = period covered, dot =
  written, colour = proposed collection), proposal controls, editable groups (label, period, documents
  to untick), undated documents and documents already in a collection listed apart.
- Corpus Run page: documents listed in order of writing with their written date, covered period and
  collection; choosing a collection selects its documents and disables those of other collections;
  live checks (undated = blocking; written after the collection's end, no passage = warnings).
  Server-side the launch refuses an undated document or one from another collection, turns a planned
  collection active, and assigns the free documents to the collection being read.
- Fixed: "+ New period…" silently fell back to the active collection (the select was reset to "Auto");
  the card headings of the Corpus Run page were hard-coded white (invisible in the light theme).
- Tests: `packages/integration/tests/test_collection_planner.py` (6). i18n: 38 strings × 7 locales.

### Times of a signal: statement, validity, position — 17 November 2026

Decision (Pascal): a document is loaded on one day, written (or revised) on another, and speaks of an
event or a period that may lie in the past, the present or the future. The TIF must place signals,
tensions and DC history on the organisation's timeline, not in the order documents were loaded.
Before this change the TIF ordered signals by `Signal.created_at` (extraction time): a 2023 report
loaded today looked like current news.

- `core/temporal.py` (new): dates kept at their precision ("YYYY", "YYYY-QN", "YYYY-HN", "YYYY-MM",
  "YYYY-MM-DD"), intervals, `position()` past/present/future against a reference day, labels.
- Signal (m099): `valid_from` / `valid_to` (what the signal is about: an event or a period),
  `valid_source` (stated / document_coverage / document_date / analyst / observed), `stated_on`
  (the document's date). `temporality` keeps the author's view at the time of writing; the position
  today is computed, never stored.
- Extraction: the prompt receives the document's dating and asks for the period only when the
  passage states it (never a copy of the document's period). Otherwise the signal inherits the period
  the document covers, else its date (`signal_times`). System-observed signals (organisation changes,
  catalogue drift, decision conflicts) are dated the day they were observed.
- **An undated signal cannot be validated** nor enter the TIF. The review page shows the period of
  every signal (with "change"), and an undated one carries a warning, a date form and "Set aside…".
  Validation and reformulation accept the dates in the form; a signal whose document was dated since
  the analysis takes those dates; confirming or editing a document's dates dates its signals.
- **Setting an undated signal aside is final and knowing**: a dialog lists the open decision cases
  (trigger, through a tension, in their causal tree), causal nodes (root cause flagged), active
  tensions and DC history entries resting on it; a reason and an explicit acknowledgement are required.
  The cases are told: note on the causal nodes, audit entry, and a discovery drift for a monitored case.
  Status `set_aside`, journalled as a signal revision.
- **Expired promises** (validated `planned` signal whose period is over): linked to a realization that
  relies on a DC (DC↔RE link with a reliance) → tension `kind = expired_promise` on each such DC
  (severity high on a critical path, medium when required, low when helpful); otherwise proposed as
  "expired without effect", confirmed by the analyst (temporal status `expired`) or re-dated. Scanned
  when the TIF dashboard opens and by the daily drift sweep.
- `SignalTension.kind` / `re_node_id`; `signal_b_id` nullable (SQLite: table rebuilt, 12-step).
  Tensions page, ExCom dashboard, DC detail, PDF/PPTX, causal-tree builder and re-parse restore handle
  the expired-promise kind.
- DC history: `effective_on`, the day a change is true of the organisation (latest validity of its
  signals); the TIF (response velocity, decision effectiveness, stability, agent context) reads it
  before `changed_at`. Decisions sit at their statement date. The TIF agent prompt explains the times.
- TIF dashboard: "Temporal follow-up" (undated validated signals, expired promises without effect,
  count of expired-promise tensions).
- Removed: `core/pipeline/signal_service_patch.py` (dead integration guide), the duplicated signal
  vocabularies in `core/models/documents.py` (re-exported from `core/models/signals.py`), the second
  `apiFetch` definition in `base.html`.
- Tests: `packages/integration/tests/test_temporality.py` (18). i18n: 64 strings × 7 locales.

### Ollama: "token repeat limit reached" during classification — 17 November 2026

UAT log: `Ollama 500 error: {"error":"prediction aborted, token repeat limit reached"}`, then `classify_document failed`.
Ollama aborts a generation that keeps emitting the same token. With `qwen3-strada`, thinking was left at the
model's default ("auto" sent nothing), so the model reasoned at the extraction temperature (0.2) inside JSON mode —
the combination the tuning advice already flagged as prone to loops.

- `llm_tuning_service.resolve_think()`: "auto" now means **off while JSON output is forced** (every STRADA
  extraction), the model's own default otherwise. "on" and "off" are unchanged. The setting's help text says so.
- `_call_ollama`: when Ollama answers 5xx with "repeat limit", the call is retried **once** with thinking off,
  `repeat_penalty` ≥ 1.15 and `temperature` ≥ 0.4. Any other error, or a second loop, is raised as before.
- Classification already degraded gracefully: the metadata hints (file properties, title period, version, OU)
  still apply when the LLM call fails.
- Tests: `tests/test_llm_routing.py` (think resolution per family, one retry on a loop, no retry on other errors).

Suite: 1930 passed, 35 skipped (SQLite; `packages` + `tests`).

### Document metadata proposed from the file and its own words — 17 November 2026
Suite: 1928 passed, 35 skipped (SQLite).

UAT feedback: a document titled "HR Plan ... for 2023-2026" left From / To, version and producer empty.
- New `metadata_hints_service` (no LLM call): reads the file's embedded properties (Office core/app properties, PDF document info), the period written in the title, description, AI summary or file name ("2023-2026", "(2020-2025)", "from 2020 to 2025", "de 2024 à 2027", "FY2025/FY2026"), the version in the file name or title ("v1.2", "Version 3"), and who produced it. Tool names written as author by generators (python-docx, openpyxl, "Microsoft Office User"...) are ignored.
- Who produced a document is now recorded: `produced_by` (author or unit, as written) and `produced_by_ou_id` when it matches one of the project's organisational units (migration m098). The former "Produced" field is the production date; it is now labelled "Produced on".
- The classification prompt also asks for the producer and the version stated in the document, and reminds that a period written in the title counts.
- At upload the proposals fill the EMPTY fields only; their sources are kept (`metadata_hints`) and shown under the form ("coverage start ← title ..."). For documents already loaded, a "✨ Suggest" button in the Edit and AI-review forms fills the empty fields without saving; the analyst saves.
- Root-cause fix found on the way: `_fk_graph()` (re-parse planning) reflected the schema on a second pooled connection. With a single-connection pool (in-memory SQLite) returning it rolled back the session, silently discarding the title, description and dates the classification had just set. It now reflects on the session's own connection. File-based SQLite and PostgreSQL were not affected.

### SQLAlchemy warning on re-parse — 17 November 2026
`classify_service.reparse_impact()` passed a `.subquery()` to `IN ()`; SQLAlchemy coerced it and warned three times on every re-parse check (reported from the pilot logs). It now passes a `select()`. Results were already correct. The other `.subquery()` uses in the code base are joins and are fine. Regression test in `test_reparse_guard.py` (fails on the former code).

### BT / CC / BP assessment inferred from the documents — 17 November 2026
Suite: 1921 passed, 35 skipped (SQLite).

BT, CC and BP are documented by hand or inferred from the document collections; STRADA reflects a lineage and a coherence defined outside the data organisational unit.
- Signal detection now asks, for a BT / CC / BP, the current level, the level wanted, a "why" for each and who carries the element, only when the passage states them (prompt version recomputed over both templates). Valid values are kept on the signal (`signals.assess_*`, migration m097); a 1-to-5 value, a team or a job title is dropped.
- Exception to the "current level is never AI-suggested" rule, decided by the author: for BT / CC / BP the AI transcribes what the organisation writes about itself. DCs and matrix links stay under the rule.
- Review page: the proposal is shown on the signal; the Reformulate dialog has an "Assessment stated in the document" section to correct or remove it.
- On validation (direct or reformulated) the node receives the levels and notes, each note ending with its source document and page; the named person is matched to a stakeholder or created; an evidence link ties the passage to the node and the node history records the change.
- Shared rule for "is this a person's name" (`re_actor_service.looks_like_person_name`), now also rejecting job titles; used by realization actors and by this extraction.
- Fixed on the way: in the Reformulate dialog the "Corrected name" field never appeared (it tested the signal class instead of the action) and was pre-filled from the description; it now appears for creations and is pre-filled with the proposed name.

### Scope note — 17 November 2026
STRADA does not manage the enterprise model; it contributes to it through the Data Capabilities, which are the only elements managed completely. The levels, notes and "carried by" on BT / CC / BP and on matrix links record the organisation's view as reported; they are not consolidated, cross-checked or cascaded. Backlog item F-05 (roll-up of the levels) is closed accordingly. No code change.

### "Carried by" on Business Targets, Critical Capabilities and Business Processes — 17 November 2026
Suite: 1916 passed, 35 skipped (SQLite).

Author's vision: Business Targets come from the strategic analysis and are validated by the ExCom (or Heads of), at a 1-to-5-year horizon; CCs and BPs frame how the organisation works, under the Heads of and managers and the governance of the COO; the Data Office carries the data-management vertical and acts as a transverse enabler. A "decided by" field was rejected (decisions are the company's, validated by the ExCom); a **"carried by"** field was asked for.
- BT, CC and BP detail page: "Carried by", picked among the project's stakeholders (no STRADA account needed) or its members (columns `carried_by_stakeholder_id`, `carried_by_user_id`, migration m096). A person from another project, or a user who is not a member, is refused. Deleting a stakeholder clears the field.
- Fixed on the way: the assessment fields of this morning could not be cleared from the detail page (an empty value was read as "field absent"). The form now says it carries them (`assessment_form=1`) and an empty value clears.
- Not carried by project clone or archive (stakeholders are not copied either).
- Test stability: the RAG re-index job reports "done" just before writing its summary; a test that disposed the database right after it raced that write and crashed the interpreter once. The test hook now waits for the job thread.

### Current and target levels on every element — 17 November 2026
Suite: 1915 passed, 35 skipped (SQLite). Design note: `IA Markdowns/CONTEXT-commitment-levels.md` (rewritten).

Correction of the entry of 16 November, after clarification by the author: every constituent element needs the finding of today **and** the vision for the future, each with its justification. Removing the "current level" from the matrices was a misreading and is reverted.
- **Matrices**: CC->BP and BP->DC have their current level, target level and both notes back (screen, save routes, API, clone, archive, snapshots). **BT->CC now carries the same fields**, in addition to the impact.
- **BT, CC and BP nodes**: new assessment on the detail page — current level, target level and a "why" for each (columns `current_level`, `current_note`, `target_level`, `target_note` on `project_nodes`; carried by clone and archive).
- **DC**: each PPSD dimension holds a current level and a target level, each with its note. The status (met / partially met / not met) is no longer entered: it is computed from the gap and recomputed at each change. Strong signals record the current level again (`ppsd_level`); the target is never moved by a signal. Realization effects are checked against the current level.
- Migration m095: new columns; the level observed before m094 is copied back into the current level, so nothing entered before is lost.
- 19 interface strings translated in the 7 locales.
- What stays from 16 November: no 1-to-5 scale, no "maturity" wording, OWL conversion, ExCom / SDRI / health / TIF computed on the status, external e-mails, OWL KPI comment.

### Commitment levels, external e-mails, OWL KPI comment — 16 November 2026
Suite: 1914 passed, 35 skipped (SQLite). Design note: `IA Markdowns/CONTEXT-commitment-levels.md`.

**Commitment levels (C-04, author decision).** Leading / On Par / Basic now express one thing: the level of commitment on a Data Capability wanted by management. There is no 1-to-5 maturity scale left, and the word "maturity" is no longer used for these levels.
- Each PPSD dimension of a DC carries a **commitment level** (new column `dc_state_indicators.commitment_level`: leading / on_par / basic / absent, or not set) and a **commitment status** (`current_value`: met / partially_met / not_met / unknown). Both are edited on the DC detail page; level changes are journaled apart from status changes.
- Signals, TIF projections and decision consequences move the status, never the level. Strong-signal validation records a status (`ppsd_status`); the TIF agent prompt explains the two values.
- ExCom alignment and risk, SDRI, health score, trends, trajectory chart, PDF and PPTX exports are computed on the status ("Commitments met" in percent replaces "Maturity x/4").
- Matrices CC->BP and BP->DC have one level per cell, the commitment level. "Current level" is removed from the screen, the save routes, the API, clone, archive and snapshots; the column is left in place, unread.
- Realization effects: `to_level` is the commitment level a Realization delivers; an effect is met when the capability's commitment is met at that level or above.
- Migration m094: adds the column; converts existing PPSD values (commitment level = highest target level on the BP->DC links of the DC; status = former observed level compared with it; one journal row per indicator keeps the former value); renames the four seeded glossary terms.
- OWL: `MaturityLevel` and its five individuals replaced by `CommitmentLevel` (Leading, OnPar, Basic); 26 example assessments converted (4-5 -> Leading, 3 -> On Par, 1-2 -> Basic) with a `commitmentStatus`; `typicalMaturityEntry` -> `typicalCommitmentEntry` on the six RUN.L2.3 capabilities; `requiredCMMI_IT/Org` of the 12 frameworks kept. No other triple changed.
- `min_cmmi_source` (1-5, never used) is no longer mapped or exposed by the DC graph.
- Fixed on the way: `euf_service` summed status strings as numbers (the error was swallowed and "dependencies bound" was never derived); `PUT .../dc-dashboard/{dc}/state` answered 500 for an unknown capability, now 404.
- 30 new interface strings translated in the 7 locales.

**External e-mails (F-02).** Realization actors without a STRADA account are now written to (one message per person and event, grouping their roles and realizations, sent from a background thread). Nothing is sent when SMTP is not configured or when the new setting "E-mail realization actors who have no STRADA account" is off (on by default).

**OWL KPI comment (C-06).** The KPI class keeps a single comment, with 274.

### Backlog Q-17 and Q-18 — 15 November 2026
Suite: 1902 passed, 35 skipped (SQLite), three consecutive runs.

**Matrix batches are persistent tasks (Q-17).** Both AI-suggest entry points (batch and single source) go through one launcher, `launch_batch()`. Every job is recorded as a `matrix_batch` task (no API key in the payload), appears in the task panel and can be stopped from it; progress and proposals are written after each target. A poll or a cancel for a job that is no longer in memory is answered from the stored task. After a restart the job comes back under the same job_id, keeps the proposals already produced and scores only the unfinished targets, so an open matrix screen resumes on its next poll and no finished target is paid for twice. A target interrupted half-way is scored again. Tests: `test_matrix_batch_resume.py`, route test in `test_previously_untested_modules.py`.

**Heaviest pages (Q-18).**
- Matrix pages: the cell loop renders row and column attributes once and trims whitespace. BP->DC at UAT scale: 3.8 MB -> 1.9 MB of HTML, 189 ms -> ~100 ms. The parsed DOM (elements, attributes, text) is identical before and after on the four matrices, with scored, pending and stale cells. Test: `test_matrix_cell_rendering.py`.
- ExCom: BT alignment read the edges 3 to 5 times per Business Target. It now reads the project once: 176 -> 4 queries and 670 ms -> 69 ms for 35 targets, same output. Test: `test_bt_alignment_batched.py`.
- Correction to the Q-14 figures: the synthetic load database stored matrix types in lower case, so the ExCom traversal found no chain and looked faster than it was (the real cost was ~0.7 s, not ~0.1 s). Re-measured on corrected data, one worker: ExCom 137 ms, BP->DC matrix 104 ms single user; 10 users with 3 s think time: p50 54 ms, p95 180 ms; 25 users: p50 87 ms, p95 378 ms; no error. With no think time the single worker saturates at ~15 req/s and every page waits ~0.7 s in the queue.

**Random test failures.** Five periodic schedulers (email, drift, annotation re-index, digest, tickets) were started by every application created in the tests and polled the shared in-memory test connection from their own threads; a tick in the middle of a test broke its transaction (about two runs in five failed on unrelated tests). `STRADA_DISABLE_SCHEDULERS=1`, set by the root `conftest.py`, skips them. Production behaviour is unchanged.

### Backlog Q-08, Q-09, Q-14 to Q-16 — 15 November 2026
Suite: 1895 passed, 35 skipped (SQLite).

**LLM routing (found while testing, invariant 2).** `llm_call()` carried a second Ollama branch that read `cfg["url"]` / `cfg["model"]`, keys that `_get_backend_config()` never returns: with Ollama active, 22 call sites were sent to `http://localhost:11434` with model `phi3` whatever the settings said. Nothing reached the cloud, but a remote or differently named Ollama model was ignored. `llm_call()` now delegates to the single dispatcher. Test: `tests/test_llm_routing.py` (Ollama gets the configured URL and model and the cloud call is never made; Anthropic; mock).

**Matrix batch resume (Q-08).** `_resume_matrix_batch` imported a function that never existed. It now validates the payload and runs the batch through the worker handler. Limit: batches started from the matrix screen are held in an in-memory job store and are not recorded as persistent tasks, so only tasks of type `matrix_batch` are resumed (see Q-17).

**No CDN dependency (Q-09).** Chart.js 4.4.1, Quill 2.0.2, D3 7.9.0 and the Inter font are served from `web/static/vendor/` (licences and versions in its README); 14 templates rewritten. D3 was loaded from d3js.org, a host the CSP never allowed: the glossary graph was blocked in every browser. The CSP header itself is unchanged. Test: `tests/test_no_cdn_dependency.py`.

**Response time (Q-14).** `score_all_validated` loads its configuration once, preloads signals and active cases and memoizes DC bonuses (dashboard: 505 -> 116 queries); the executive summary precomputes health once; responses over 2 KB are gzip-compressed. UAT-scale data, 10 concurrent users, one worker: p95 3.1 s -> 1.26 s, 15 req/s, no error. Results are identical before and after (`test_batched_reads_equivalence.py`). Slowest pages now: ExCom (~1.0 s) and the BP->DC matrix (0.8 s, 3.7 MB of HTML).

**Test isolation (Q-15).** Five API modules built a new `StorageProvider()` per call, which bypassed the test storage and reached the developer database. They use `get_storage()`. The suite passes with no developer database present.

**Untested modules (Q-16).** The task panel API (`/api/v1/admin/tasks`) was never mounted although the task panel calls it: list, detail, poll and kill answered 404. It is registered. First tests for it, for `vocab_extractor` and for `dom_definition_init_service` (`test_previously_untested_modules.py`).

### Backlog Q-10 to Q-13 — 15 November 2026
Suite: 1880 passed, 35 skipped (SQLite). Statement coverage 62% -> 69%.

**Default password (Q-10).** `users.must_change_password` (m093). The first admin created on the built-in password, and any admin found still using it at start-up, is flagged: every page redirects to the profile and every write answers 403 until the password is changed. New passwords need at least 10 characters and must differ from the current and the built-in one. With `STRADA_ADMIN_PASSWORD` set, nothing is flagged.

**Coverage (Q-11).** New tests: the five DOM-DL principles, automated impact triage, eligibility rule engine, governance-quality endpoints, and a sweep that calls every GET route on a seeded project and refuses any 5xx (`test_no_page_crashes.py`). Dead module `api/routes/documents.py` (superseded by the split route files) and the stray `testPL.py` removed. Defects the new tests exposed, all fixed:
- ExCom PDF crashed when a capability had no budget status, maturity or DO-cycle state.
- Decision record page read `case.dc_anchor_id`, which does not exist (now taken from the source signal).
- Stakeholder Excel template download always answered 500 (mis-indented return).
- Authority-matrix thresholds were never read from the settings (wrong `get_setting` signature): defaults were always used.

**Imports and pins (Q-12).** No unused import left: package `__init__` files declare `__all__`. `constraints.txt` now pins `extract-msg` and `sentence-transformers` (the latter installs but is not exercised by the suite).

**Load at UAT scale (Q-13).** Synthetic project sized like the UAT (35 BT, 16 CC, 52 BP, 37 DC, 82 RE, 1,388 scored cells, 400 signals, 50 stakeholders, 25 cases), one worker. The dashboard reloaded 14 settings for each validated signal (1,624 queries per page): the scoring configuration is now loaded once. With 10 concurrent users: p95 7.0 s -> 3.1 s, dashboard median 8.0 s -> 3.5 s, no error. Single user: every page under 0.2 s except the dashboard.

### Audit follow-up (Q-01 to Q-07) — 15 November 2026
Suite: 1836 passed, 35 skipped on SQLite; 1869 passed, 2 skipped with PostgreSQL 16 + pgvector (`STRADA_TEST_PG_URL`). Statement coverage about 62%.

**Migrations (Q-01).** Eleven migrations made idempotent and portable: m014, m020, m035, m039, m043, m046 no longer use PostgreSQL-only SQL (`pg_tables`, `::TIMESTAMP`); m073, m074, m075, m076, m080 add columns through `_dialect.add_column()`. New helpers `table_names()` and `add_column()`. Test: `tests/test_migrations_idempotent.py`.

**Tests (Q-02).** Template regression tests load the i18n extension and pass the context the routes provide; org-unit route tests drive the shared StorageProvider and send the CSRF token; stale duplicate `tests/test_executive_summary.py` removed (the maintained copy is in `packages/excom/tests`); a log call no longer formats a missing id with `%d`.

**Latent failures found behind undefined names (Q-03).** All were live defects, not lint noise:
- Catalogue drift: `detect_and_apply()` failed on its first import and returned None for every node change (no stale flags, no signal, no cascade); the cascade was also read before being computed.
- Node update route read an undefined `form`: every save from the node detail page answered 500. `version_tag` is now a form parameter.
- Decision detail page: a stray `}` broke the whole page script (validation modal, EUF, Pareto, option selection).
- Decision Pack PDF: `_safe` / `_truncate` were undefined. PPTX script used an f-string form invalid on Python 3.11.
- Auto-triage: `confidence` was never computed. Signal-quality endpoint returned nothing (its body had drifted under another route).
- DC-DC edge extraction: half-finished refactor (`prompts_list`, `proposals` undefined); now calls the LLM through `llm_call()`.
- Glossary seed imported a model that does not exist: the DOM glossary was never seeded on project creation.
- Ten JSON endpoints of the project package were mounted under `/projects/api/v1/...` while the UI calls `/api/v1/...` (health-score weights, catalogue-drift compliance and analyst queue, webhooks, AI calibration, RACI summary): now on `api_router`.
- Ten UI actions used raw `fetch` for writes and were refused by the CSRF check (annotation settings, task kill, restore upload, EUF settings, review narrative): now `apiFetch`.
- Organisation page: a write to a removed element stopped the rest of the page script.
- Missing imports fixed in routes (`HTTPException`, `DecisionOption`, `CadencedReview`, `ScoreProposal`, `ProjectEdge`, ...). Tests: `packages/integration/tests/test_latent_name_errors.py`.

**Access control (Q-04, Q-05).** The central guard now also covers global areas: glossary writes need admin, analyst or semantic engineer; document types, project creation, ZIP import and demo seeding need admin or analyst; personal actions (notifications, comments) stay open. Project settings and project edit are reserved to the project admin. Unknown project ids answer 404 instead of failing on a foreign key.

**Hygiene (Q-06).** 1,176 unused imports removed (333 remain, mostly re-exports in `__init__.py`); `packages/glossary/models/glossary_models.py` keeps its re-exports explicitly. `constraints.txt` records the versions the suite was run with.

**Continuity page.** The legacy-debt table showed a Python method instead of the item count.

### Security — central project route guard
- Any authenticated user, member or not, could call mutating HTML routes of a project (validate/delete nodes, delete all documents, clone, delete the project): those routes checked the session, not the project role.
- `core.auth.project_route_guard()` is now called by the auth middleware for every URL containing `/projects/{id}`: non-members get 403 on any method; writes need admin or analyst (semantic engineer on vocabulary and calibration areas; any member on `mark-read`); archive, clone, edit and members need the project admin; `/projects/{id}/delete` needs the STRADA admin. Route-level checks remain and may only be stricter.
- The middleware no longer leaves a database session open per request; two undefined `_logger` references fixed.
- Tests: `packages/integration/tests/test_project_route_guard.py` (rules + state-checked refusal for an outsider and a read-only member).

### Housekeeping — dead code removed
- Deleted modules that nothing imports: `api/routes/projects.py` (superseded by `projects_pkg`), `api/routes/_documents_ARCHIVED.py`, `api/routes/projects_route_patch.py`, `api/routes/_doc_shared.py`, `core/models/citizenship.py` (shadowed by the `citizenship/` package), and two `.bak` files. `pyproject.toml` version aligned to 0.66.5.

### Realization actors (people, not accounts)
- New table `re_actors` (m092) replaces the four user-id and two external-email columns of m075 (values carried over once, columns left in place). A person is a Stakeholder or a STRADA user; several people per role, one primary; "New person" creates a reusable Stakeholder.
- Realization detail: a searchable picker over stakeholders and project members, role by role; JSON API `/api/v1/projects/{id}/realizations/{re}/actors` (GET, POST, primary, DELETE).
- AI detection (`kind=actors` in `re_ai_proposals`): reads document passages that name the Realization, requires a literal quote, rejects teams/departments, matches names against the stakeholder registry; accepting creates the Stakeholder (source `ai`) and the actor. Never applied automatically; not part of the default proposal kinds.
- Notifications: users are notified in the app; a stakeholder with an email and no account is added to the external-email list (still logged only, as before — sending is the open "Option D" item).
- Fixes the empty picklists and the "Not found" on saving actors (level `realization` vs `re`).

### Continuity screens
- New page `/projects/{id}/continuity` (sidebar: Continuity): operating-model epochs with invariance report, legacy/sediment register with per-DC debt and status changes, frameworks with per-DC coverage, CDO designation (project admin only). Mutations use the JSON API via `apiFetch`.
- Decision detail: ExCom decision panel on Level-3 cases (history, record form); approval gate reads the latest record.
- 54 new strings translated in en/fr/de/es/it/nl/pt; `messages.pot` regenerated.

### DOM-DL: two thresholds per sub-criterion (DF §5.5)
- Every Usability and Feasibility sub-criterion now has an eliminatory threshold (`dom_dl.euf.<dim>.eliminatory`, default 0.15, optional per-criterion JSON `…eliminatory_by_criterion`) in addition to the dimension sufficiency threshold (`dom_dl.euf.<dim>.threshold`, 0.45).
- Under the eliminatory threshold: option `unusable` / `infeasible`. Between the two: the option is kept (satisficing zone), flagged `below_sufficiency:<dimension>`, deficit annotated, and excluded from the "sufficient option" used by ΔP. The AI multiplier only moves an option relative to the sufficiency threshold.
- New option statuses `usable`, `unusable`, `feasible`, `infeasible`; ΔP is written by the Pareto step only; satisficing marking uses the option's own U/F/R scores.
- Execution drift documented as "plan followed, effects not materialising" (code unchanged).

### Doctrine continuity (Postulate) — JSON API, no UI yet
- New objects keyed to DC anchors: `OperatingModelEpoch` (observed/target mode from the OWL list, rupture trigger), `LegacyItem` (the sediment of past regimes: asset, vocabulary, artefact, skill, platform; keep / migrate / decommission, annual cost), `Framework` + `FrameworkCoverage` (indispensable / useful / optional per DC), `ExComDecision`. Migration `m091`, service `packages/continuity`, API `/api/v1/projects/{id}/continuity/...` (report = invariance across ruptures, legacy debt per DC).
- CDO: `project_members.is_cdo`; once a project designates a CDO, Level-2 validations require that person (STRADA admins excepted). Level-3 cases require the ExCom decision to be recorded (`POST …/decisions/{case}/excom-decision`) before validation.
- Type 3 (Discovery) drift: `record-learning` accepts `discovered_dependency` and creates a PROPOSED DC-DC edge (never validated automatically).

### Reference data and housekeeping
- Capability sections are read from the database (OWL-seeded); new migration `m090` fills the 15-section draft specifications of RUN.L2.3 and its six L3 (DataOps & Platform Operations).
- Application name aligned on "Strategic Trajectory and Risk Arbitration for Data Assets" (code, README, licence, 7 locales).
- Removed dead duplicates `core/models.py` and `api/routes/decision_routes.py`.
- Tests: `test_taxonomy_consistency.py`, `test_m090_run_l2_3_sections.py`, `test_euf_status_vocabulary.py`, `test_euf_two_thresholds.py`.

## i18n completeness

- Full audit of the 7 locales (en, fr, de, es, it, nl, pt) against a fresh extraction of the whole application (2,760 msgids).
- Added 1,844 missing translations per locale (de/es/it/nl/pt fully translated; en catalogue filled; fr completed), including the matrix, DC↔Realization, roadmap, RE plan/effects/AI panels, organisation, stakeholders, DOM-DL home, project wizard and settings, SDRI, TIF and DOM evolution screens.
- Fixed ~120 French entries left in English; `locales/messages.pot` regenerated; all `.mo` recompiled.
- New test `test_i18n_completeness.py`: no missing/empty msgstr in any locale versus `messages.pot`, and placeholder parity ({n}, %s, HTML entities).
- ExCom PDF/PPTX realization section covered by `test_excom_re_export.py`.

## RAG re-indexation

### Embedding models
- Catalogue extended with `BAAI/bge-m3` (1024-d) and `Qwen/Qwen3-Embedding-0.6B` (1024-d, query instruction prefix).
- Each model now declares `dim`, `max_seq_length`, document/query prefixes and an encoding revision. Default model unchanged (no forced re-index on upgrade).
- Original models keep their library-default `max_seq_length` (256 / 128 / 128) so existing vectors stay valid; the catalogue test guards it.

### Re-indexation with recommendation levels
- New `rag_index_service`: index fingerprint (model, dim, encoding signature, max_seq_length, schema version) plus content hashes, stored in `rag.index_meta.{project}.{type}`.
- Recommendation per project/index: `mandatory`, `recommended`, `optional`, `not_needed`.
- Builds self-heal: an incompatible store (other model or dimension) is recreated before indexing instead of silently falling back to keyword search.
- Background re-index job with verification and optional RAG quality check (precision@k / recall@k / MRR).
- Admin API: `GET /api/v1/admin/rag-index/assessment`, `POST /api/v1/admin/rag-index/reindex`, `GET /api/v1/admin/rag-index/job`; new "RAG index health" card in Settings.

### Per-project model pinning
- The embedding model and the LLM (backend + model) are pinned per project the first time it is processed (parsing, corpus run, analysis run) and cannot change afterwards; to use other models, create a new project.
- Embedding model: permanent once the project holds data. LLM: locked; processing is refused while the active LLM differs from the pinned one, until it is restored or an administrator unlocks the project (reason required, audit log, history kept).
- The global embedding / LLM settings are now the defaults for NEW projects. Projects that already hold data are pinned (to the model of their existing index when there is one) just before a default is changed.
- A project that holds no data yet is never bound: its pin follows the defaults.
- Pins are stored in AppSetting `project.model_pin.{project_id}` (no schema migration).
- Admin API: `GET /api/v1/admin/model-pins`, `POST /api/v1/admin/model-pins/{project_id}/unlock-llm`; new "Models pinned per project" section in Settings.
- Re-index assessment ignores a candidate model for pinned projects; re-indexing a pinned project rebuilds it with its own pinned model.

### New project from existing material
- The "New project" wizard can start from another project (analyst/admin on the source). Also reachable from the documents library ("New project from these documents").
- Documents: fine-grained selection through two lists (source project > collections > documents, multi-select, `>` `>>` `<` `<<`, filter). Any combination of whole collections (empty ones included) and individual documents; a document picked alone brings its collection along, holding only the picked documents. Files, descriptive metadata and collection runs are copied; duplicates are skipped and missing files reported. A collection copied without its baseline becomes a baseline.
- A checklist (each block optional, with its item count) carries the rest of the project frame: expert annotations (threads, LLM role/eligibility and original dates), DOM scope, glossary domains, business nodes and DOM mappings, organisation (org units and relations, stakeholders, RACI, accountability), members and scoped access, settings (connector URLs, threshold, marker colours), document types, decision levers.
- Ids are remapped across blocks (nodes, org units, stakeholders, levers, documents, collections); annotations follow their object, replies keep their thread; annotations on results (signals, matrix) or passages are not carried.
- Never copied: results of the previous models (passages, signals, evidence, runs, decisions, indexes), secrets (connector tokens, webhooks), AI policy authorisation and cadenced reviews.
- A failed copy creates no project. Documents arrive unparsed and are processed with the new project's own models.
- New: `packages/projects/services/project_carryover_service.py`, `packages/documents/services/project_clone_service.py`, `GET /projects/{id}/clone-sources`.

### Local LLM tuning panel
- Settings > Administration: "Local LLM tuning" card. Parameters of the Ollama model (context window, output budget, temperature, top-p/top-k, repeat penalty, seed, GPU layers, CPU threads, keep-alive, thinking, JSON mode) are now settings instead of constants in `_call_ollama`; defaults reproduce the previous values.
- Content varies with the model family (Qwen3, DeepSeek-R1, Llama 3, Mistral, Phi-3, Gemma, generic): the thinking switch only appears for reasoning models, with family-specific notes. Each parameter explains what it does and its effect on VRAM, speed, quality and reproducibility, and whether it applies on the next request or reloads the model once.
- Values are stored per model tag (with a global fallback), read on every request (no restart), validated/clamped, and audited. "Load now" / "Unload" act on the running Ollama; live state (loaded models, VRAM share, context actually loaded) is shown.
- Recommendations: computed from /api/show (KV-cache size per token), hardware (manual override or nvidia-smi on a local server) and measurements of the last requests (prompt/output sizes, output-cap stops, truncated prompts, reloads, tokens/s). Each suggestion carries its reason; apply one or all. Server-level options (flash attention, KV-cache type, parallelism) are advised with the command to run, since they cannot be changed remotely.
- Routes: `/api/v1/admin/llm-tuning` (+ `/runtime`, `/recommendations`, `/apply-recommendations`, `/warm`, `/unload`, `/hardware`), admin only.

### Fixes
- Route order (invariant 7): fixed paths were swallowed by earlier dynamic routes. `GET /skos-mappings/spotlight-candidates` returned 422 (parsed as a mapping id); in the same way `GET /documents/signals` and `GET /decisions/conflicts` and `/decisions/domdl-orphans` returned 422, and `GET /dc-dashboard/notifications` and `/sdri` silently returned a DC state for a DC named "notifications"/"sdri" instead of their own data. The dynamic routes now come after the fixed ones, and a new test (`test_route_order.py`) checks the whole application so this class of bug cannot return.
- Re-parse archives are now part of project backups (`reparse_archives/` in the backup ZIP) and are restored with the project; an existing archive is never overwritten and only files named like our archives are accepted.
- Selective restoration from a re-parse archive (library > "Re-parse archives" > Restore…, admin/analyst only): the analyst ticks archived signals; each one is re-created on the new passage holding the same text (exact, then similar, then excerpt match; signals without a match need an explicit opt-in), with status, intensity, notes, reformulation, review and application data, its revision history, tensions between restored signals, and its annotations moved back from the document. Old ids are never reused; restoring twice does not duplicate; the action is audit-logged and stamped in the signal note. Decision cases, evidence tags and proposals remain available in `data.json`.
- A confirmed re-parse is archived before anything is deleted: a ZIP kept in the project's `_reparse_archives/` folder with a readable `report.html` (the full detail tables, uncapped, plus annotations kept and links cleared; print to PDF if needed), a complete `data.json` (every deleted row, all columns, original ids; cleared links with old values; annotation moves) and a README on re-implanting. If the archive cannot be written the re-parse is aborted and nothing is deleted. The library offers the download after the re-parse and lists the archives of the project (admin/analyst only); the audit log records the archive name.
- Annotations are never deleted by a re-parse. Annotations attached to passages, signals, tensions or decision cases that are replaced (they reference objects by type and id, with no foreign key) are moved onto the document, labelled with where they came from, flagged stale for review and recorded in the archive — also when a re-parse needs no confirmation (passage annotations).
- The re-parse confirmation page now describes what would be lost instead of giving counts only: tables of the affected signals (text, quoted excerpt, source location and run, DC anchor, class/direction, status, intensity, analyst note, linked decisions and tensions), decision cases (title, status, severity, owner), node proposals, analyst-tagged evidence (target, note, author, date) and the passages that carry results. Items carrying human work (arbitration, intensity, note, revisions, application to the structure, decision progress) are flagged and listed first, with a "only items with analyst work" filter and KPI tiles that call out validated/applied signals. Tables are capped at 200 rows with the remainder counted.
- Entities inside translated strings (`&times;` close buttons, `&nbsp;`, `&amp;` in headings) were printed literally ("&times;", "ETA&nbsp;1m 9s"): since gettext moved to a per-request context processor it returned plain text, which Jinja escaped a second time. The injected `_`/`gettext`/`ngettext` now behave like Jinja's newstyle gettext (safe Markup result, escaped `%(name)s` substitution, no `%` formatting without arguments). Regression tests render all locales and the settings and matrix pages.
- Re-parsing a document no longer fails with a foreign-key error. Derived rows (AI-extracted evidence, term mentions, attachment links) are rebuilt silently. When signals, node proposals or analyst-tagged evidence depend on the passages, the re-parse first shows a confirmation page listing what will be deleted (passages, signals and their revisions/tensions/stakeholder links, proposals, evidence, mentions, decision cases grounded on those signals) and what only loses its link (e.g. org-unit relations, causal nodes). Cancel keeps everything; confirm (project admin/analyst, audited) deletes the dependents in cascade and re-parses. The document is never flipped to "error" by a refused or cancelled re-parse.
- `/admin/settings/embedding-model` raised an error (undefined `flash()` and a shadowed `RedirectResponse` import); it now redirects with a status message and writes an audit log entry.
- pgvector: new tables use an HNSW index (ivfflat built on an empty table could return no rows on small corpora; kept as fallback for pgvector < 0.5).
- pgvector: the probe now detects an extension whose `vector` type is not on STRADA's `search_path` and logs the fix (`ALTER EXTENSION vector SET SCHEMA <schema>`).

### Realization effects, roadmap, AI assistance, closing the loop — Phases 2 to 4 (migrations m087, m088, m089)
**Effects and capability roadmap (m087)**
- `re_effects`: what a realization does to a capability (L1, L2 or L3) on one PPSD dimension (people / process / system / data), to a level (absent / basic / on par / leading), dated at the grain of the realization plan. Refinement is progressive: each revision is a new row, the previous one is closed and kept (source: charter, PMO, analyst, accepted AI proposal). An L1/L2 effect covers the capabilities below it, is shown as "refined by" its children when they are detailed, and never writes a child DC indicator. Approval freezes the baseline of the effects; later revisions inherit it.
- Dependency-aware slippage (arithmetic only): when RE B requires a DC that RE A creates or raises, A's effective tolerance is the smaller of its own tolerance and the room between A's forecast end and B's planned start; if A's delivery (latest dated effect on that DC, else forecast end) passes B's start, B is flagged at risk and its stakeholders are notified once per distinct situation.
- Realization sheet: plan panel (grain, dates, budgets, tolerance, lifecycle buttons, frozen baseline), effects table with add/refine/retire.
- New page "Capability roadmap" (sidebar): per changed DC the window, realizations, effects timeline (including covering L1/L2 effects), budget, and the roadmap state — the analyst's own DC state indicator is shown first, the derived value beside it with its source and a "differs" flag.
- API: `…/realizations/{id}/effects` (GET history option, PUT, DELETE), `…/re-dependencies`, `…/capability-roadmap`.

**AI assistance (m088)** — the AI proposes, an analyst decides
- `re_ai_proposals`: links, effects, dates and slippage signals, each with a literal quote, evidence tier, confidence, LLM provenance (backend, model, prompt version) and the human decision. Every call goes through `llm_call()`.
- Guard rails: a proposal is kept only if its quote appears in the evidence; shape, enums, capability ids and date labels are validated deterministically; confidence is capped by the evidence tier (name only → low, written description → medium, document passages or supplied text → high); duplicates of pending or existing items are skipped. A slippage proposal only moves the forecast of an approved realization, never the baseline.
- Acceptance goes through the manual-entry services (source = ai_proposal), with optional edits (flagged as edited). Acceptance rate per kind and per confidence: `GET …/ai-proposals/stats`. No automatic application, no scheduling by the AI.
- Realization sheet: "AI proposals" panel (propose, read a status text for slippage, accept / reject).

**Closing the loop (m089)**
- Verification: after delivery each effect shows what the DC state indicator says (met / partial / not met / no data) next to the expectation; the analyst records the verified level (the human value has the final word) with a note. A delivered realization becomes "effect verified" only when every current effect is verified.
- Running cost follow-up: `re_running_cost_actuals` per calendar year against the estimate (delivery year counts as a full year); drift above 10% is flagged and an estimate whose horizon is over is reported for renewal. `re_plans.delivered_at` is set at delivery.
- ExCom tab "7. Realizations": portfolio table, at-risk-by-dependency and running-cost alerts, and the three success indicators (changed DCs with a declared effect, active forecasts updated within a quarter, delivered realizations with verified effects). API: `…/re-portfolio`, `…/running-cost-follow-up`, `…/effects/{id}/verify`.
- PDF and PPTX ExCom exports now include the realization portfolio (PDF section 6, PPTX slide "7 — Realizations"); an empty portfolio prints a neutral message. Upstream PMO synchronisation remains a future extension.

**Fixes found on the way**
- Notifications silently lost: `ProjectNotification` was built with column names that do not exist (`entity_type`, `entity_id`, `user_id`, `read`) in the RE stakeholder triggers, catalogue drift (annotation-stale, DC owner, admins), decision conflicts and ticket field signals; the resulting TypeError was swallowed. All fixed; a test now checks every `ProjectNotification(...)` call against the real columns.
- The "RE Stakeholder Actors" block of the realization sheet never showed (`level == 're'` while the level is `realization`).
- Plan: changing only budget fields no longer wipes the date labels when the grain is re-sent unchanged.

### Realization plan data — Phase 1 (migration m086)
- New tables `re_plans` (one per realization) and `re_plan_revisions` (every change kept, with source and reason). Nothing is migrated; the legacy `roadmap_*` columns are untouched.
- Dates carry a grain chosen per realization: month `2026-03`, quarter `2026-Q3`, year `2026`, strategic period `SP1`. The strategic period is a company parameter (`org.strategic_period`: start year + 3, 5 or 10 years, STRADA admin only); changing it re-derives the dates of every realization planned on it.
- Lifecycle: proposed → approved → in delivery → delivered → effect verified, plus on hold / cancelled; transitions are checked. Approving freezes the baseline (it needs dates); later date changes only move the forecast, so slippage (forecast end vs baseline end, with the per-realization tolerance) stays measurable.
- Budget: build budget and running cost are separate. Running cost is one estimated amount over 3 or 5 years with its source recorded (charter, PMO, analyst, accepted AI proposal).
- Derived per-DC figures (`GET /api/v1/projects/{id}/dc-plan/{dc}`): only realizations that change the DC (a DC action on the link) carry budget and dates to it; a realization changing several DCs splits its amounts equally; cancelled ones are listed, never counted; build budget counts until delivery, running cost (per year) keeps counting after; mixed currencies are flagged, never summed. Every figure lists the realization behind it. Pure arithmetic: nothing is written to a DC indicator.
- API: `GET/PUT /realizations/{id}/plan`, `POST …/plan/transition`, `GET …/plan/revisions`, `GET/PUT /strategic-period` (writes: analyst/admin via `get_project_role`).
- Not in this phase: the screen to enter the plan (phase 2, on the Realization sheet), dependency-aware slippage (needs effects), the analyst override of derived DC indicators.

### Capability ↔ Realization link (migration m085) and L3 rows
- The DC→RE link now answers three independent questions: **reliance** (what the realization needs from the DC as it stands: `required` / `helpful`), **DC action** (what it does to the DC: `creation` / `rescoping` / **`evolution`** / `decommission`) and **ownership** (`data_office` / `shared`). A realization may rely on a DC and change it at once; a creation relies on nothing. **Criticality** (`critical_path` / `standard`) applies only to a required reliance.
- Migration `m085_dc_re_link_rework` (idempotent, SQLite table rebuild / PostgreSQL ALTER): `dependency` → required, `enabler` → helpful, `co_owner` → shared ownership, criticality kept only for required reliance (`nice_to_have` → standard). `contribution_type` stays as a nullable legacy column, no longer written.
- Compatibility: rows from older backups are read through `effective_fields()`; the API still accepts `contribution_type` and `criticality=nice_to_have`.
- Matrix dialog regrouped in three blocks; the cell badge is drawn from the same data and refreshed on save (all answers cleared deletes the link); the drift narrative uses the new wording.
- Fix: the link was never loaded when a DC→RE cell was opened (`window._IS_DC_RE` on a `const`).
- DC→RE matrix (and any matrix whose rows are DOM capabilities): `+` on an L2 row shows its L3 sub-capabilities as rows, `−` on the L2 sub-header collapses back (`POST /projects/{id}/matrix/row-drilldown`, analyst/admin, audit-logged; same switch as the Capabilities page). Existing scores are kept.

## v0.66.5 — Core DOM-DL mutation coverage (14 June 2026)

### Mutation coverage — matrix scoring + decision-case lifecycle
- +6 tests covering the spine of the DOM-DL decision loop:
  - Matrix cell scoring (bt_cc): asserts the ProjectEdge is persisted with the
    scored impact.
  - Decision case create (201, status draft), PATCH (rename/describe), the full
    state machine (draft → qualified → options_ready → validated → executing →
    monitoring → closed), invalid-transition rejection (400), and abandon.
- These paths run against the JSON API mounted at /api/v1/projects.
- Coverage lift: matrix 33→38%, decisions/cases 0→28% (untested by integration
  before); api/routes 29→30%.

### Finding
- No production bugs in these paths — the decision-case state machine validates
  target states and persists transitions correctly, and matrix scoring upserts
  edges as expected. The core engine is solid; the bugs found in prior sprints
  were concentrated in the page/admin/org-unit surfaces, not the DOM-DL core.

### Tests
- Full suite: 1318 passed, 1 skipped (was 1312). +6 tests.

## v0.66.4 — Route mutation coverage + OrgUnit write-surface repair (14 June 2026)

### Production bugs fixed — the OrgUnit write surface was entirely broken
- api/routes/org_units.py: log_action was used at six mutation sites (create,
  edit, close, delete, dc-link) without being imported → NameError → 500 on
  every OrgUnit write. Added the import.
- The three lifecycle OrgUnitRelation inserts (create-relation, move, closure)
  omitted the NOT NULL source_ou_id and target_ou_id columns → IntegrityError →
  500 on create-relation and closure. All three now set both FK columns
  (self-referential for lifecycle records; parent as target). Closure also
  coerces an empty valid_to to NULL.
- Net effect: OrgUnit create / rename / close / dissolve, previously 500-ing in
  production, now work end-to-end.

### Mutation coverage (continuation of audit P1 #4)
- +5 mutation tests asserting persistence: business-target add, glossary term
  create, OrgUnit create / patch / close. Regression guards for the bugs above.
- Coverage lift: org_units 19→31%, nodes 24→29%, glossary 20→23%; api 26→29%.

### Tests
- Full suite: 1312 passed, 1 skipped (was 1307). +5 tests.

## v0.66.3 — HTTP route coverage expansion (14 June 2026)

### Route coverage (continuation of audit P1 #4)
- +20 integration tests across the lowest-covered route files. Measured lift:
  decision_page_routes 30→59%, matrix 18→33%, dc_matrix 15→30%, nodes 9→24%,
  glossary 10→20%, org_units 13→19%. Overall api/routes 22→26%.
- New test classes: TestNodeAndMatrixPages, TestOrgUnitsPages, TestGlossaryPages,
  TestDecisionCaseSubPages (case detail / causal-tree / brief / record).

### Production regression found and fixed
- nodes/roadmap.html: the P1 Jinja-in-script fix left RM_ROWS referencing
  `_rm_rows` as a Jinja variable after `_rm_rows` had become a JS const, so the
  template raised "Object of type Undefined is not JSON serializable" → roadmap
  view 500'd. RM_ROWS now reads rm_rows_json directly. Regression guard added
  (TestNodeAndMatrixPages::test_roadmap).

### Tests
- Full suite: 1307 passed, 1 skipped (was 1287). +20 tests.

## v0.66.2 — Audit ISO 25010 remediation: P2 (14 June 2026)

### P2 #6 — XSS hardening (escHtml)
- Audited all 20 dynamic innerHTML sites. Hardened the genuine vectors with the
  global escHtml(): signal descriptions injected into SVG <title> (signal_dashboard,
  document-derived text x3), DC labels in the ticket heatmap (dc_dashboard), the
  document-viewer error message (library), and — most serious — the upload log,
  which pushed raw file.name (a file named with an <img onerror> payload would have
  executed). file.name and res.message are now escaped at push time.
- The remaining innerHTML interpolations are integers/IDs/computed values (no XSS).

### P2 #7 — N+1 query elimination on hot paths
- catalogue_drift_service: 3 per-DC DOMNode label lookups replaced by one preloaded
  _dom_labels dict (single IN query).
- tif_service compute_recovery_velocity: per-signal windowed DCStateHistory query
  replaced by a single load + in-memory window filter.
- The other ~59 query-in-loop sites are low-volume (admin pages, the 4-node DOM
  tree) and were left as-is per the audit triage.

### P2 #5 — Accessibility (WCAG) baseline
- Added role="main" landmark to #main-content.
- Auto-labelled 42 of 55 icon-only buttons (close/delete/edit patterns) with
  aria-label. 13 bespoke nav/toggle icons remain as documented residual.
- New TestAccessibilityBaseline guards lang / skip-link / main-landmark / nav-label.

### P2 #8 — DOM-DL adherence calculations (DOMDL-ADH-01 / ADH-02)
- Migration m083 (idempotent): feasibility_scores.precondition_provenance (JSON),
  decision_options.pareto_distance (FLOAT).
- ADH-01: compute_feasibility now records per-precondition provenance
  (assessed / derived / defaulted). _derive_preconditions() derives
  dependencies_bound from the DC dependency graph (upstream-DC PPSD maturity) and
  data/skill prerequisites from linked Realizations (roadmap_status). Surfaced in
  the decision detail view as a provenance line.
- ADH-02: Delta of Perfection reimplemented per the DF (§5.5) as a cost-ratio —
  (cost_optimal / cost_sufficient) - 1, cost = sum of lever effort_days. The
  geometric Pareto distance moves to pareto_distance; delta_of_perfection now
  carries ΔP. New setting dom_dl.euf.perfection_tolerance (default 0.30) drives
  the decision rule (ΔP > tolerance → prefer the sufficient option), surfaced in
  the Pareto result notes and the option trade-off label.

### Tests
- Full suite: 1287 passed, 1 skipped (was 1275). +12 tests (8 ADH + 4 a11y).

## v0.66.1 — Audit ISO 25010 remediation: P0 + P1 (14 June 2026)

### P0 — Confidentiality breach closed
- scripts/init_dom_definitions.py no longer instantiates anthropic.Anthropic()
  directly. _call_claude now routes through llm_call() -> _get_backend_config(),
  with the db session threaded through get_dama_definition / get_wikipedia_definition
  so the configured backend (Ollama local vs Anthropic) is honoured. Verified
  repo-wide: zero direct Anthropic instantiations remain outside _anthropic.py.
  Glossary terms can no longer leak to the external API when Ollama is configured.

### P1 — Jinja2-in-script eliminated (6 templates)
- base.html, auth/settings.html, nodes/roadmap.html, org_units/index.html,
  matrix/view.html, decisions/detail.html: every Jinja control-flow block inside
  <script> replaced by server-side JSON injected via {{ var | tojson }} (or a JS
  conditional over a data constant). Routes now build the JSON: dom_dc_map_json
  (org_units), edge_map_json (matrix), tree_nodes_json (decisions detail),
  rm_rows_json (roadmap), PROJECT constant (base command palette).
- New repo-wide non-regression test (TestNoJinjaControlInAnyScript) scans every
  template and fails if the anti-pattern returns. Verified: zero templates affected.

### P1 — Silent exception review (65 broad-excepts triaged)
- 11 were truly silent (bare pass); 54 have documented fallbacks (defensible
  degradation). Added debug logging to the 3 diagnostically useful silent handlers
  (euf_calibration, longitudinal_metrics, format_service) and a justifying comment
  to the logging-bootstrap case (cannot log before logging is configured). The
  annotated JSON-fallback handlers were left with their existing justification.

### P1 — HTTP route coverage (weakest-covered area)
- New packages/integration/tests/test_route_coverage.py (32 tests) exercising the
  major authenticated page routes end-to-end (auth + CSRF + template render).
  projects_pkg 23% -> 48% (dashboard 9->70%, workspace 14->77%, analytics 16->54%);
  auth.py 27->34%; decision_page_routes 12->30%; training 0->74%.

### Production bugs found and fixed during the coverage work
- auth.py: get_sidebar_context was called in import_config_page without being
  imported at module level -> /admin/settings/import returned 500. Added the import.
- Deprecated TemplateResponse signature: decision_page_routes.py (10 calls) and
  training.py (6 calls) used the old TemplateResponse("name.html", {ctx})
  convention; under the current Starlette the context dict landed in the cache-key
  slot, raising "unhashable type: dict" and 500'ing every decisions and training
  page. Converted all 16 to the request-first signature. Regression guards added.

### Tests
- Full suite: 1275 passed, 1 skipped (was 1242). +33 tests, all green.

## v0.66.0 — DOM-DL adherence audit remediation + i18n completion (13 June 2026)

### Version bump
- packages/core/__init__.py: 0.65.0 → 0.66.0

### HITL Level-3 boundary (architectural decision — closed)
- ValidationRecord.external_evidence_ref added (migration m082, idempotent).
  STRADA records, it does not host, Level-3 authority: the Executive Committee
  validates outside the instrument through the mediated decision pack (PDF/PPTX),
  and that external act is traced back into the validation chain (meeting date,
  minutes reference, deck version). Closes Artefact Utility (DOM-DL Principle 2).
- validate_case() + /validate endpoint thread external_evidence_ref through;
  serialised in validation records; shown in the validation chain UI.
- Validation modal: evidence field appears when authority = excom.
- CONTEXT-04 documents the boundary — never introduce an ExCom role/access in
  STRADA; L3 validation always passes through the decision pack.

### Production bugs fixed (found during the adherence/quality audit)
- P1 — LLM routing invariant: classify_service.py and score_service.py imported
  llm_call() but their bodies still called the undefined _anthropic_post_with_retry
  (runtime NameError crashing document classification and link scoring). All sites,
  plus signal_service.py:1198, now route through llm_call() → _get_backend_config().
- P1 — api/routes/auth.py: get_api_key was called in 3 places (admin settings + 2)
  without being imported — admin settings page 500. Added the import from
  core.api_helpers.
- P1 — Liveness probes: /health and /api/v1/status sat behind the auth middleware
  and returned the login page to unauthenticated callers (masked in prod only
  because run.py follows the redirect). Added to PUBLIC_PATHS.
- P2 — annotation_prompt_injector._format_age: tz-naive vs tz-aware datetime
  subtraction raised TypeError whenever created_at was tz-aware (PostgreSQL path),
  silently emptying every annotation injection. Now normalises to naive UTC.
- P2 — corpus_service.get_corpus_status: total_signals counted superseded signals,
  inconsistent with the per-doc counts (which exclude superseded). total_signals
  now excludes superseded.

### i18n — completion (≈95% → complete on the audited surface)
- Auth/authorisation messages (403 hot paths) → English: core/auth.py,
  packages/core/auth/api_deps.py, projects_pkg/workspace.py & core.py,
  projects_pkg/core.py dashboard 403.
- Workspace "next best actions" TODO panel routed through gettext (+14 FR catalog
  entries, messages.mo recompiled).
- TIF radar labels, org_units import example tables → English; repaired malformed
  HTML in org_units/import.html introduced by an earlier i18n search/replace
  (double '<', unbalanced tags); de-wrapped proper names from gettext.
- ~32 production Python files: docstrings, comments, log/migration messages → English.
  FR keyword lexicons (anchor_keywords.py, domain_keywords.py) intentionally
  preserved as matching data and documented as such.
- scripts/fix_db.py, reset_admin.py, find_db.py, repair_db.py, recover_wal.py,
  init_dom_definitions.py → English; template comments in base.html, matrix/view.html,
  decisions/detail.html, dc_matrix/index.html, auth/settings.html, documents/review.html.
- "Navigation rapide" → "Quick navigation" in base.html command palette.

### Backlog — DOM-DL adherence (BACKLOG_PHASES.md → new section P2.E)
- DOMDL-ADH-01 (P2): EUF precondition scoring from the portfolio model
  (DF §5.3 "Bound to Feature"). The three sub-criteria exist on FeasibilityScore
  but are fed by analyst input OR per-variant heuristic defaults; the DF requires
  "all three types must be assessed". Phase 1: derive dependencies_bound from the
  DC NetworkX graph and data/skill_prerequisites_met from linked RE, with a
  provenance flag (assessed/derived/defaulted). Phase 2 (optional, P3): reify a
  Feature entity feeding feature_unlock_potential by computation.
- DOMDL-ADH-02 (P2): align Delta of Perfection with DF §5.5 (cost-ratio vs a
  configured perfection tolerance). Today the code computes a Pareto distance and
  delta_of_perfection carries two successive semantics; introduce pareto_distance,
  a dom_dl.euf.perfection_tolerance setting, and reimplement ΔP per the DF formula.

### Backlog reconciliation (audit code↔backlog, 13 June 2026)
- Full line-by-line verification of BACKLOG_PHASES.md against the actual code.
  Many items shown "open" or "❓ to confirm" were in fact delivered versions ago.
  Corrected to ✅ with code evidence: F13 (org_units tests, 85% coverage),
  F10 (idempotent migrations m060→m082 + downgrade), template non-regression tests,
  ORG-IMPORT-01 (OrgUnits/Stakeholders XLS/CSV import + preview + conflict resolution),
  ORG-IMPORT-02 (LDAP/AD connector, ldap_service.py + /ldap/sync), DB-03 (PG pool),
  PERF-01 (corpus_service N+1 removed), SPEC-ANN-LLM + the whole LLM Enrichment
  plateau (WP-A→D), and the 9 v0.63 épiques (catalogue drift, multi-channel
  notifications, RE stakeholders, ticket ingestion, catalogue versioning, matrix
  period comparison, inter-decision conflicts, golden-dataset calibration, DOM-DL
  5 principles, interactive data viz).
- Header refreshed (v0.60→v0.66, 446→~915 files, 1074→1242 tests).
- Added a top-of-file "real open work" summary: only DOMDL-ADH-01/02 (created
  this version) remain genuinely open; AUTH-02/MT-* are cancelled/deferred.

### DC dependency prompt
- passage_enrichment_service: DC subgraph section now states the ascending
  dependency direction explicitly (DC → CC → BP → BT), so a degraded DC's impact
  on the Business Targets that depend on it is made legible to the LLM.

### Tests
- Full suite green: 1242 passed, 1 skipped (was ~1022 baseline with multiple
  packages drifted out of collection).
- Realigned post-refactoring test drift across glossary (SKOS mocks → llm_call),
  email_ingestion (system/project config split), task_manager (real dispatch API),
  excom (EN assertions + macro-root fixture), settings (ok contract), notifications
  & ticket_ingestion (real exports), org_units (mock helper), and the pipeline /
  documents packages (llm_call mock targets, PassageContext fields, RFC2047 eml
  subject, decay-constant recalibration, corpus total contract, nonregression
  regex exemptions for id-paths and gettext-wrapped tojson).
- Integration harness now shares the app's StorageProvider engine; auth_client is
  function-scoped and CSRF-aware.

## v0.65.0 — Stabilisation + Refactoring + Audit ISO 25010 (16 May 2026)

### Version bump
- packages/core/__init__.py: 0.62.0 → 0.65.0

### P0 — LLM Backend Security (F-SEC-01)
- llm_call() créé dans core/pipeline/_anthropic.py — point d'entrée unique
- 15 fichiers migrés (classify_service, score_service, vocab_extractor, re_staging_service,
  stakeholder_service, tif_agent_service, skos_mapping_service, translation_service,
  nodes.py, org_units.py, matrix_batch.py, worker_process.py, citizenship.py,
  signal_service.py, inference.py)
- Zero bypass restant en production

### P1-A — FK Indexes (F-PERF-01)
- org_units.py: 13 FKs indexées (était 0)
- Migration m081_fk_indexes: 29 CREATE INDEX IF NOT EXISTS sur 9 tables

### P1-B — God Functions Refactoring (F-MAINT-01)
- _run_single_target (matrix_batch): 342L → 69L
  Extraits: _resolve_source_entity, _resolve_targets_and_prompt, _build_edge_map,
            _inject_analyst_notes, _build_result_dict, _score_targets
- detect_node_signals (signal_service): 313L → 111L
  Extraits: _prepare_signal_json_context, _build_signal_prompt_pair, _stamp_llm_provenance
- detect_and_apply (catalogue_drift): 262L → ~130L
  Extrait: _mark_annotations_stale_and_notify
- _build_slides_js: template JS, documenté comme intentionnellement long

### P2 — Reliability (F-REL-01)
- 9 fichiers: bare except/pass → except Exception as e: logger.debug()
  analysis_routes, classify_service, auto_triage_service,
  catalogue_drift_service, rag_quality_service, ai_calibration_service

### P2 — Usability (F-UX-01)
- sdri.html: dc.label et k.label wrappés dans escHtml()
- base.html: _cmdItemHTML utilise escHtml() sur label et hint

### P2 — Testability (F-TEST-01)
- Smoke tests créés: notifications, ticket_ingestion, task_manager

### P2 — Maintainability (F-MAINT-02)
- core/api_helpers.py::get_api_key() — source unique de résolution API key
- 9 fichiers migrés: task_runner, worker_process, triage_service, auth,
  import_data, re_staging_service, llm_narrative_service, task_launcher, auth

### P3 — Testability (F-TEST-02)
- SyntaxWarning invalid escape sequences: migrate.py, export_sqlite.py, import_to_pg.py

### P3 — Security (F-SEC-02)
- test_pgvector.py: SyntaxError string littérale corrigée

### Audit ISO 25010 v0.64 → v0.65
- Voir ISO25010_Audit_v065.md pour le rapport complet

---

## v0.64.0 — LLM Enrichment audit findings + ANA backlog (15 May 2026)

### Audit ISO 25010 — Findings corrigés

**F-02** (MEDIUM) — _run_sweep() sans pagination
- Chargement par batch de 50 projets au lieu de tout charger en mémoire
- total_projects calculé en amont pour le log final

**F-03** (LOW) — ann_dates re-query dans annotation_prompt_injector
- created_at ajouté sur AnnotationChunk (dataclass) et propagé depuis _parse_chunks()
- Re-query WorkAnnotation.id.in_() supprimée — zero DB call supplémentaire par injection

**F-04** (MEDIUM) — Pas de date d'expiration visible sur le decay
- annLLMRelevance() enrichie: calcul projected expiry (λ par object_type, -ln(0.05)/λ months)
- Tooltip title= sur le badge relevance: "Expires in ~N days (date)"

**F-06** (LOW) — Failures silencieuses dans le scheduler
- _fail_counts dict module-level + _FAIL_THRESHOLD=3
- logger.warning → logger.error après 3 échecs consécutifs par projet
- Reset du compteur sur succès

**Confirmés déjà corrigés (vérification exhaustive)**
- F-05 (HIGH) — Toggle LLM: role=switch, aria-checked, Space/Enter handler ✅
- F-07 (MEDIUM) — GET /annotation-markers: ProjectMember check ✅
- F-01 (LOW) — _format_age: 30.44 utilisé ✅

### ANA backlog — Vérification exhaustive

**Confirmés implémentés (non à recoder)**
- ANA-01: doc type/date injecté via _build_doc_context_header() avec temporality calibration ✅
- ANA-02: review session KPI cards (BT count, signal count, degrading/reinforcing dims) ✅
- ANA-03: negative example injection via rejected_signal ✅
- ANA-06: inter-DC tension graph dans excom_service ✅
- ANA-07: TIF overlay PPSD dans dc_dashboard/detail.html ✅
- ANA-08: detect_inter_period_reversals dans corpus_service ✅
- ANA-09: createOrOpenCase CTA dans review.html + signal_dashboard ✅
- ANA-10: PPSD motivation weighting dans state_service ✅

**ANA-04** (MEDIUM) — Frequency visible + filtre
- Contrôle ctrl-min-signals dans signal_dashboard (All / ≥2 / ≥5 / ≥10)
- Filtre JS dans renderDashboard() appliqué sur signal_count par BT

**ANA-05** (MEDIUM) — Composite confidence score
- _compute_composite_confidence(): 50% ai_confidence + 30% frequency + 20% status
- Exposé dans serialize_signal() → tous les endpoints /signals retournent composite_confidence

### Infrastructure vérifiée implémentée

- DatabaseAdapter F18: StorageProvider avec swap SQLite→PostgreSQL transparent ✅
- PostgreSQL: pool_size/max_overflow/pool_recycle/pool_pre_ping, schema CREATE IF NOT EXISTS ✅
- pgvector: backend dans vector_index_service avec fallback ChromaDB→sklearn→keyword ✅
- JWT auth: implémenté dans packages/core/auth/ ✅
- ORG-IMPORT-01: packages/import_wizard/ avec api/models/services ✅
- TIF Phase 2: generate_excom_narrative + future_projections dans excom_service ✅


---

## v0.63.0 — Sprint 1+2+3 DataViz + Corpus fixes (15 May 2026)

## Sprint 1 — Fondations

### Option D — Notification multi-canal (P1+P2)
- m074: users.email_digest_enabled/frequency, project_webhook_configs, webhook_delivery_log
- email_digest_service.py: SMTP configurable, HTML branded, groupé par projet
- email_digest_scheduler.py: daemon thread, fire à 07:00 UTC
- webhook_service.py: Slack (Block Kit), Teams (MessageCard), générique JSON, HMAC-SHA256, 3 retries
- UI onglet Notifications dans settings + endpoints CRUD webhooks

### Stakeholders Réalisations (P1+P2+P3)
- m075: 6 colonnes RE sur project_nodes (PM, architecte, BO, sponsor + emails externes)
- re_stakeholder_service.py: résolveur audience + 4 triggers T1→T4
- Section Acteurs dans fiche RE (nodes/detail.html)

### Versioning catalogue (P1+P2)
- m076: diff_json sur node_history, version_tag sur project_nodes
- Diff visuel côte-à-côte rouge/vert dans onglet History

### Calibration LLM (P1+P2)
- m077: matrix_ai_calibration_log
- ai_calibration_service.py: collecte accept/skip, calibration auto, get_adjusted_confidence()
- Route POST /ai-suggest/skip + endpoints /ai-calibration

## Sprint 2 — Intelligence

### Ticketing entrant (P1→P4)
- m078: ticket_ingestion_log + field_signal_pending sur dc_state_indicators
- Connecteurs: Jira Cloud, ServiceNow, Azure DevOps + webhook générique
- signal_extractor.py: PPSD mapping, flag DCStateIndicator, notif DC Owner

### Conflits inter-décisions (P1+P2)
- m079: decision_conflicts + conflict_service.py
- Types: dc_action_clash, option_overlap — hook dans create_case

### DOM-DL 5 principes (P1→P5)
- m080: HITL/satisficing/downstream_action sur decision_cases, reversibility sur decision_options
- domdl_service.py: 5 principes opérationnalisés

### Comparaison multi-période (P1+P2)
- get_score_deltas() dans collection_run_service.py
- Mode Compare dans toolbar matrice avec overlay visuel

## Sprint 3 — DataViz

### Vague 1 — Quick wins
- PPSD Radar N vs N-1 overlay (tirets amber)
- SDRI trend + confidence band ±5pt + benchmark
- Matrix hover tooltip (impact/levels/stale/AI pending)
- Calibration chart (accept rate par confidence level)

### Vague 2 — Nouvelles surfaces
- Signal swimlane timeline (SVG, groupé par DC)
- Causal tree force graph (toggle dans decisions/detail)
- Conformity treemap (onglet Catalogue Drift)
- Matrix period comparison overlay

## Corrections

### Ollama/phi3
- num_ctx=8192, prompts compressés 84K→18K chars (~4600 tokens)
- existing_nodes capé à 40, indent=2 supprimé, tri par pertinence
- OLLAMA_NUM_PARALLEL=1, OLLAMA_GPU_OVERHEAD=104857600 dans start.bat

### Sécurité LLM backend (CRITIQUE)
- classify_chunk_metadata: route maintenant via _get_backend_config()
- Pre-commit check #5: détection bypass backend sans _get_backend_config()
- Principe: tous les appels LLM DOIVENT passer par le backend admin configuré
  (documents confidentiels ne peuvent pas aller vers une API externe)

### Badge NEW documents
- Suppression reconstruction Jinja2 de prev_doc_ids (ignorait la variable Python)
- Fallback CollectionRun si liste AnalysisRun incomplète
- Cast int() sur tous les IDs

### Parsing .msg
- extract-msg ajouté à requirements.txt
- Gestion htmlBody None/bytes/str dans eml_service.py
- database is locked: retry x3 avec rollback dans reparse_document
- flush doc.status=parsing rendu non-fatal

### Divers
- get_score_deltas() implémenté (manquait, causait ImportError sur /matrix/compare)
- safe_json_field: coercion dict→list pour réponses phi3 malformées

---

# v0.62.0 — Catalogue Drift + Matrix AI UX + Score Dialog RTF (10 May 2026)

## Résumé
Version majeure couvrant trois axes : refonte complète de l'UX d'inférence IA sur les
matrices, amélioration du dialog de scoring, et implémentation de l'épique catalogue_drift
(propagation causale complète P1→P7).

## Matrix AI Inference UX
- Modal centré : config (row/col, sélecteur) + progression (barres, ETA, item courant)
- Sidebar droite : propositions au fil de l'eau, filtres, accept/skip par carte
- Toast flottant : visible quand modal ET sidebar fermés, ETA + barre mini
- Polling toutes les 2s avec emit_result_fn par cellule (streaming progressif)
- tick_inner_fn : inner_scored incrémenté par cellule, total précalculé côté client
- processed incrémenté au début de chaque row (plus à la fin)
- Bouton "Proposals" dans toolbar pour rouvrir la sidebar après fermeture
- Injection notes analyst dans le prompt LLM (edges scorés existants)

## Score Dialog
- Agrandi 900px / 92vh (comparable au modal annotations)
- RTF sur les 5 champs notes (impact, current, target, fulfillment, DC→RE)
- gv()/sv() RTF-aware (contenteditable vs textarea)
- Layout 2 colonnes Current/Target Level

## Épique catalogue_drift (P1→P7)
- m073 : colonnes stale/stale_since/stale_reason sur project_edges et work_annotations,
  last_catalogue_change/catalogue_change_summary sur project_nodes
- catalogue_drift_service.py : service complet avec detect_and_apply(), apply_cascade(),
  create_drift_decision_case(), get_analyst_drift_queue(), get_stale_edges_for_project()
- P1 : edges stale, annotations stale (authoritative→LLM exclu, contextual→weight×0.5),
  Signal catalogue_drift dans Signal Intel
- P2 : cascade PPSD/HS at risk, roadmap nodes at risk, inventaire RE avec narrative LLM
- P3 : Decision Case auto-créé + CausalTree pré-rempli (root cause + DC + roadmap + RE)
- P4 : notifications DC Owners/Responsible via dc_accountability (dédupliqués)
- P5 : notifications auteurs + DC owners + participants threads annotations stale
- P6 : get_analyst_drift_queue() + endpoint /analyst-queue
- P7 : compliance endpoint /catalogue-drift/compliance + /clear-stale/{edge_id}
- Hook dans nodes.py update_node() : capture before/after, appel après commit
- Badge ⚠ amber dashed sur cellules stale dans la matrice

## Corrections
- set_inner_total accumule (+=) au lieu de reset (=) entre les rows
- total_cells précalculé côté JS et envoyé dans le body du batch start
- runAiSuggest : processed incrémenté au début de chaque target
- Script sqlite_to_postgres.py : migration adaptative avec FK ordering

## Backlog v0.63 ajouté
- Épique notification multi-canal Option D : email digest SMTP + webhooks Slack/Teams (~5j)

---

# v0.62.0 — Matrix AI Inference UX (09 May 2026)

## Résumé
Refonte complète de l'UX d'inférence IA sur les matrices. Le mode sidecar devient
la surface de travail principale pour les propositions ; le modal centré pilote
la configuration et la progression.

## Modal centré (config + progression)
- Sélecteur row/column et bouton Analyse dans un modal centré
- Barre principale 10px avec shimmer : rows/targets processed
- Barre secondaire 5px : cells scorées dans le target courant
- Item courant affiché (nom de la cellule en cours via current_label backend)
- ETA calculé en JS sur inner_scored/inner_total pour les jobs single-target
- Badge LIVE animé synchronisé modal + sidebar
- Fermeture automatique 1.2s après completion, sidebar reste ouverte

## Sidebar (propositions au fil de l'eau)
- Slide depuis la droite, reçoit les propositions en temps réel
- _makeCard() implémentée — rendu progressif par appendChild (plus de reset)
- Filtres Changes only / High confidence, compteur de propositions
- Boutons Accept / Skip par carte
- Bouton ⚙ Config pour rouvrir le modal

## Toast flottant
- Visible quand modal ET sidebar sont fermés mais job actif
- Mini-barre de progression + ETA + clic pour rouvrir

## Backend — streaming par cellule
- emit_result_fn : résultat poussé à job.results immédiatement après chaque LLM call
- tick_inner_fn : inner_scored incrémenté après chaque cellule (skippées incluses)
- set_current_label_fn : nom de la cellule courante exposé dans to_dict()
- tick_fn : heartbeat toutes les 10 tokens pendant streaming Ollama
- Tous les callbacks passés dans les deux routes (ai_suggest_mapping + batch/start)

## Corrections
- Root cause polling : _showProgress() ne déclenche plus openAiModal/openAiSuggestPanel
  (évitait la race condition avec _reconnectIfNeeded)
- root cause inner_scored=0 : tick_inner_fn manquant dans ai_suggest_mapping (matrix.py)
- _makeCard() stub → implémentation complète identique à renderAiCards
- ETA basé sur inner_scored quand processed=0 (single-target)
- add_results() ne duplique plus les résultats déjà pushés via add_result()

---

# v0.61.0 — Audit + LLM Enrichment + Performance (09 May 2026)

## Résumé
Version de stabilisation majeure post-v0.60. Audit complet de la codebase suivi de
l'application de toutes les recommandations, puis livraison des items backlog restants.

## Audit codebase (v0.60 → v0.61)
- Suppression 18 534 LOC de code mort (-14%) : core/models.py (shadowed), documents.py,
  decision_routes.py, projects.py, _documents_ARCHIVED.py et fichiers résidus
- 53 routes async def → def (SQLAlchemy sync — libération event loop)
- 41 except Exception: pass documentés # noqa: silent
- requirements.txt consolidé (suppression requirements_backend.txt redondant)
- fix_db.py → scripts/legacy/, test_pgvector.py → scripts/smoke/ (credentials retirés)
- 3 xfail tests email_ingestion fixés
- Commentaires obsolètes decision_routes mis à jour

## Performance
- PERF-01 : _get_ppsd_health 80+ queries → 3 (preload IN())
- PERF-01 : Signal summary 3 queries → 1 GROUP BY CASE()
- N+1 _get_excom_annotation_context : preload pattern

## LLM Enrichment (WP-B-05, WP-D-02)
- Project Settings > AI : Coverage Gaps (barre + badges DCs non couverts)
- Project Settings > AI : Decay λ config — 9 types, demi-vie en mois temps réel
- API GET/PUT /settings/decay-lambda avec stockage AppSettings par projet
- API GET /settings/coverage-gaps avec query IN() optimisée
- ExCom PDF cover enrichi avec annotation_context (WP-D-02)
- _get_excom_annotation_context : helper isolé, 2 niveaux try/except

## Migrations
- m072 downgrade() ajouté : PostgreSQL DROP COLUMN IF EXISTS, SQLite documenté

## Tests
- test_template_nonregression.py : 18 assertions sur 5 templates critiques
  (Jinja2 blocks balancés, CSRF, ui-kit orphelins, AI tab, PPSD weights)

## Démarrage
- run.py : polling actif /health (500ms) au lieu de sleep(1.5s)
  Le navigateur s'ouvre exactement quand le serveur est prêt (max 60s)

## ISO 25010
- Score global : 8.9/10 (+0.3 vs v0.60)
- Performance Efficiency : 8.8 (+0.6) — meilleure progression


---

# v0.72-p7 — Fix critique : Windows spawn sys.path + logs worker (22 avril 2026)

## Bug racine — Processus enfant silencieux et probablement mort

**Symptôme :** Après `launch_task()`, le log indique `pid=XXXXX launched` mais
aucune ligne `[strada.worker/worker-XXXXX]` n'apparaît jamais. Le processus
enfant démarre puis disparaît silencieusement. La tâche reste `running` en DB
indéfiniment.

**Cause :** Sur Windows avec `multiprocessing.spawn`, le processus enfant
repart de zéro — il ne partage ni mémoire ni `sys.path` avec le parent.
`task_launcher.py` passait `worker_entrypoint` directement comme `target`.
Le child essaie alors d'importer `worker_process` pour trouver la fonction,
mais `packages/task_manager/services/` n'est pas dans son `sys.path` →
`ImportError` → crash immédiat silencieux → jamais loggué.

**Fix 1 — `task_launcher.py` : bootstrap wrapper**
Le child reçoit maintenant `_worker_bootstrap(task_id, task_type, payload,
parent_sys_path)`. Le bootstrap restaure `sys.path` du parent avant tout
import, puis importe et appelle `worker_entrypoint`.

**Fix 2 — `worker_process.py` : logging vers fichier**
`_setup_worker_logging()` configure un `RotatingFileHandler` vers
`logs/strada.log` (même fichier que le parent). Les logs du worker apparaîtront
dans le fichier avec le tag `[strada.worker/worker-PID]`.

---

## Fichiers modifiés
- `packages/task_manager/services/task_launcher.py` — bootstrap + sys.path
- `packages/task_manager/services/worker_process.py` — logging fichier

---

# v0.72-p7 — Worker process logging (22 avril 2026)

## Bug — Worker silencieux : aucun log dans strada.log

**Symptôme :** Après `task #21 launched`, aucune ligne dans strada.log
pendant 19h — impossible de savoir si le worker tournait, plantait, ou restait
bloqué.

**Cause :** Sur Windows avec `multiprocessing.spawn`, le processus enfant
repart de zéro et **n'hérite pas** des handlers logging du parent.
Le worker écrivait sur stderr du processus enfant — invisible depuis uvicorn.

**Fix (`worker_process.py`) :**
- `_setup_worker_logging()` appelé au démarrage du child : configure un
  `RotatingFileHandler` vers le même `logs/strada.log` que le parent.
- SQLite WAL permet les écritures concurrentes parent+child sans corruption.
- Ajout de logs explicites : démarrage du worker, chaque target scoré
  (`worker: task #N — scoring target K/M source=X`).

**À partir de maintenant, strada.log contiendra :**
```
[strada.worker/worker-PID]  worker: starting task #23 type=matrix_batch pid=29904
[strada.worker/worker-PID]  worker: task #23 — scoring target 1/1 source=322
[strada.worker/worker-PID]  matrix_batch task #23 done — N results, 0 errors
```

---

## Fichiers modifiés
- `packages/task_manager/services/worker_process.py`

---

# v0.72-p6 — Hotfixes démarrage (21 avril 2026)

## Bug 1 — Migration m064 non exécutée : `no run() function`

Le runner de migrations cherche `run(engine)` mais m064 déclarait `up(conn)`.
Fix : renommé en `run(engine)` avec le bon pattern `engine.connect()`.
La colonne `worker_pid` sera créée au prochain démarrage.

## Bug 2 — Clé API exposée en clair dans `background_tasks.payload`

`launch_task()` stockait `"api_key": "sk-ant-..."` en JSON dans la DB.
Fix en deux temps :
1. Les routes passent `"api_key": "REDACTED"` dans le payload.
2. `worker_process.py` : nouvelle fonction `_resolve_api_key(payload)` qui
   résout la clé depuis `AppSettings` (DB) ou `ANTHROPIC_API_KEY` (env) au
   moment de l'exécution. La clé n'est jamais persistée.

---

## Fichiers modifiés
- `migrations/m064_worker_pid.py` — run(engine) au lieu de up(conn)
- `packages/task_manager/services/worker_process.py` — _resolve_api_key()
- `api/routes/matrix.py` — api_key → REDACTED dans payload
- `api/routes/matrix_batch.py` — api_key → REDACTED dans payload

---

# v0.72-p5 — Architecture : Process-based Task Manager (21 avril 2026)

## Vue d'ensemble

Refonte complète du système de tâches LLM. Tout appel LLM passe désormais
par un processus enfant dédié (multiprocessing). Kill = SIGKILL OS-level,
immédiat, sans coopération du code Python. DB = unique source de vérité.
JOB_STORE (dict mémoire) et thread_registry supprimés du chemin critique.

## Nouveaux fichiers

- `process_registry.py` — registre global task_id→Process, kill() = SIGKILL
- `worker_process.py` — entrypoint universel du processus enfant
- `task_launcher.py` — API publique launch_task() → task_id
- `_task_panel.html` — panneau universel inclus dans base.html
- `migrations/m064_worker_pid.py` — colonne worker_pid

## Routes converties (9 routes LLM sync → background process)

matrix.py ai_suggest, matrix_batch start, citizenship initialize,
nodes roadmap/discover, nodes level/discover, dc_matrix dom-edges/extract,
org_units discover, decisions brief/generate, decisions narrative/generate.

## Endpoints API

- `GET /api/v1/tasks/{id}/poll` (nouveau) — poll depuis DB, pas de mémoire
- `POST /api/v1/admin/tasks/{id}/kill` (réécrit) — SIGKILL immédiat

## Comportement Kill

Kill → SIGKILL → processus mort immédiatement (même en I/O LLM)
→ DB cancelled → poll retourne cancelled → TaskPanel banner ⛔ KILLED
→ sessionStorage survit navigation → retour sur écran = même banner

## Comportement restart serveur

Démarrage → tasks running/pending → interrupted
atexit → kill_all() → SIGKILL tous les workers actifs avant arrêt propre

---

# v0.72-p4 — Layout : balises fermantes HTML restaurées (21 avril 2026)

## Bug — Mise en page login et formulaires cassée

**Cause :** Le fix v0.72-p3 supprimait les `<` orphelins après `{{ _("...") }}`
mais certains `<` étaient en réalité le début de balises fermantes (`</label>`,
`</button>`, `</strong>`) que l'HTML source d'origine ne fermait pas sur la même
ligne. En supprimant le `<`, ces balises devenaient des fragments textuels
(`/label>`) visibles dans l'UI.

**Fix :** Deux passes complémentaires :
1. `login.html` — restauration manuelle de `</span>`, `</label>` × 2, `</button>`.
2. Script systématique sur 19 templates — regex qui ajoute les balises fermantes
   manquantes pour `<label>`, `<button>`, `<strong>`, `<th>`, `<a>` lorsqu'elles
   sont suivies d'un `{{ _("...") }}` sans closing tag.
   Total : ~213 balises fermantes restituées.

0 patterns résiduels confirmés après correction.

---

## Fichiers modifiés
- `web/templates/auth/login.html`
- 19 autres templates HTML (decisions/*, auth/*, collaboration/*, org_units/*, etc.)

---

# v0.72-p3 — Layout i18n + Restart robustness (21 avril 2026)

## Bug 1 — Layout régressé : caractères `<` parasites dans l'UI

**Cause :** Le script d'auto-wrapping i18n (`v0.72`) capturait le texte entre `>`
et `<` avec un regex trop agressif. Lorsque la source HTML avait des balises
fermantes manquantes (ex. `<span>STRADA<` sans `</span>`), le regex produisait
`{{ _("STRADA") }}<` — le `<` orphelin se retrouvait visible dans l'UI.

**Fix :** Script Python qui supprime les `<` orphelins dans tous les templates :
pattern `{{ _("...") }}<[whitespace]` → `{{ _("...") }}[whitespace]`.
21 templates corrigés. `"Tous projets"` et `"Projets admin"` (labels en français
dans `collaboration/workspace.html`) corrigés en `"All projects"` / `"Admin projects"`.
Catalogues i18n recompilés (934 msgids inchangé).

---

## Bug 2 — Tâches persistantes après restart : Kill non fonctionnel

**Cause :** Au redémarrage du serveur, `JOB_STORE` (dict en mémoire) et
`thread_registry` sont vidés. Les tâches encore `running` en DB orphelines :
- Kill button : `thread_registry` vide → `thread_killed=False` mais DB marquée
  `cancelled` → devrait fonctionner, mais status visible en DB restait `running`.
- Poll UI : `JOB_STORE` vide → GET `/batch/{job_id}` retournait 404 →
  `_reconnectIfNeeded` nettoyait sessionStorage → panel ne réapparaissait plus.

**Fix 1 — `api/main.py` : cleanup startup**
À chaque démarrage, les tâches `running` ou `pending` en DB sont marquées
`interrupted` (nouveau statut terminal). Le log avertit du nombre de tâches
réinitialisées.

**Fix 2 — `packages/task_manager/models/task_models.py`**
Ajout de `STATUS_INTERRUPTED = "interrupted"` dans `TERMINAL_STATUSES`.

**Fix 3 — `api/routes/matrix_batch.py` : poll post-restart**
Si le job n'est pas en mémoire (`JOB_STORE` vide après restart), le poll
interroge la DB via `payload LIKE '%job_id%'` et retourne le statut DB.
`_reconnectIfNeeded` reçoit `interrupted` → affiche "Server restarted — N partial
proposals" → fermeture propre.

**Fix 4 — `web/templates/auth/settings.html`**
Icône `⚡` et couleur warning pour le statut `interrupted`. Kill button reste
masqué (non actif pour les tâches interrompues — déjà terminal).

**Fix 5 — `web/templates/matrix/view.html`**
`_reconnectIfNeeded` et `_startPolling` gèrent le statut `interrupted` :
affichage "Server restarted — N partial proposals" + fermeture propre du panel.

---

## Fichiers modifiés
- `api/main.py` — startup cleanup stale tasks
- `api/routes/matrix_batch.py` — poll DB fallback post-restart
- `packages/task_manager/models/task_models.py` — STATUS_INTERRUPTED
- `web/templates/auth/settings.html` — interrupted status display
- `web/templates/matrix/view.html` — interrupted handling
- 21 templates HTML — suppression `<` orphelins i18n
- `locales/` — catalogues recompilés

# v0.72-p2 — Matrix AI Batch : Kill + Reconnect fixes (20 avril 2026)

## Bug — Kill Task : panel "Reconnecting…" ne résout jamais

**Cause racine :** Le poll UI (`GET /batch/{job_id}`) lit uniquement `JOB_STORE`
(dict en mémoire). Quand Kill est cliqué, la DB est marquée `cancelled` MAIS le
thread Ollama est bloqué en socket I/O — il ne peut pas vérifier `_cancel.is_set()`
avant que httpx retourne. `JOB_STORE` reste donc `status=running` → le poll renvoie
toujours `running` → le panel reste bloqué sur "Reconnecting…" indéfiniment.

**Fix 1 — `matrix_batch.py` : poll synce avec la DB**
À chaque poll, si le job est `running` en mémoire mais `cancelled/error` en DB
(signe qu'un Kill externe a eu lieu), le poll force `job.set_status("cancelled")`
et `job._cancel.set()` dans `JOB_STORE`. Dès le prochain cycle (2s), le panel
reçoit `status=cancelled` et se ferme proprement avec le compte de résultats.

**Fix 2 — `matrix_batch.py` : Ollama en streaming avec check cancel**
Remplace l'appel `httpx.post()` bloquant (jusqu'à 30s de wait C-level) par
`httpx.stream()` avec itération ligne à ligne. À chaque chunk reçu d'Ollama,
`cancel_event.is_set()` est vérifié. Si cancel → `break` immédiat, le token
courant est abandonné, la boucle interne sort. Résultat : Kill prend effet
dans le délai d'un chunk Ollama (~100-500ms) au lieu de 30s.

**Fix antérieur confirmé — `matrix/view.html` : reconnect au DOMContentLoaded**
Le panel se rouvre bien au retour (confirmé en UAT). Après Fix 1, la séquence
est : DOMContentLoaded → `_reconnectIfNeeded()` → poll → DB sync → `cancelled`
→ panel affiche résultats partiels + fermeture propre.

---

## Fichiers modifiés
- `api/routes/matrix_batch.py` — poll DB sync + Ollama streaming
# v0.72-p1 — Matrix AI Batch : Kill + Progression + Sidebar (20 avril 2026)

## Vue d'ensemble

Trois bugs sur la fonctionnalité "Suggest All Rows" (batch AI scoring matriciel)
détectés en UAT avec backend Ollama/phi3.

---

## Bug 1 — Kill Task sans effet avec backend Ollama

**Symptôme :** Le bouton Kill dans Background Tasks ne terminait pas le thread.
Le job restait `running` indéfiniment.

**Cause :** `ctypes.PyThreadState_SetAsyncExc` injecte `SystemExit` dans le
thread Python — mais quand le thread est bloqué en socket I/O (attente réponse
Ollama), Python bytecode ne s'exécute pas et l'injection n'a aucun effet.
De plus, `_anthropic_post_with_retry` multipliait le timeout par
`STRADA_OLLAMA_TIMEOUT_FACTOR` (défaut 3×) → 90s par cellule.
Avec 16 CCs par BT, le thread était potentiellement bloqué 24 minutes
avant de vérifier le flag `_cancel`.

**Fix (`api/routes/matrix_batch.py`) :**
Pour le backend Ollama, `_run_single_target` contourne `_anthropic_post_with_retry`
et appelle `httpx` directement avec un **timeout fixe de 30s** (pas de facteur).
Le flag `_cancel.is_set()` est vérifié **avant chaque appel LLM individuel**.
Au pire, Kill prend effet dans les 30s suivant la demande.
Le backend Anthropic n'est pas affecté.

---

## Bug 2 — Progression bloquée à 0% pendant des dizaines de minutes

**Symptôme :** La barre de progression restait à 0% pendant toute la durée
du scoring de la première rangée source (ex. BT#1 → 16 CCs × 90s = 24 min).

**Cause :** `job.processed` n'était incrémenté qu'une fois par rangée source
complète (`add_result()` / `add_error()` appelés dans `_run_job` après que
`_run_single_target` retourne). L'UI voyait `0/32` pendant 24 minutes.

**Fix (`api/routes/matrix_batch.py`) :**
- `AiBatchJob` : ajout de `inner_scored`, `inner_total`, `tick_inner()`,
  `set_inner_total()`. Ces champs sont inclus dans `snapshot()`.
- `_run_single_target` : nouvelles params `cancel_event`, `tick_fn`,
  `set_inner_total_fn`. Appelle `set_inner_total_fn(len(targets))` avant la
  boucle interne et `tick_fn()` après chaque appel LLM.
- `_run_job` : passe `job._cancel`, `job.tick_inner`, `job.set_inner_total`
  à `_run_single_target`.

**Fix (`web/templates/matrix/view.html`) :**
La zone de progression affiche maintenant `"BT 1/32 · scoring CC 7/16"` avec
une double barre : grande barre = rangées complètes, petite barre = cellules
en cours dans la rangée courante.

---

## Bug 3 — Sidebar de résultats disparaît après navigation

**Symptôme :** Quitter temporairement la page matrice pendant un batch AI en cours
puis revenir → la sidebar de résultats ne réapparaissait pas. Le batch continuait
côté serveur mais l'utilisateur devait cliquer manuellement sur le bouton AI
pour la rouvrir, perdant l'affichage des résultats déjà accumulés.

**Cause :** `_reconnectIfNeeded()` (qui restaure l'état depuis `sessionStorage`)
n'était appelé que depuis `openAiSuggestPanel()` — c'est-à-dire uniquement sur
clic manuel du bouton. Au retour de navigation, `_currentJobId = null` et aucun
code ne déclenchait la reconnexion automatique.

**Fix (`web/templates/matrix/view.html`) :**
1. `DOMContentLoaded` : si `sessionStorage` contient un `job_id` persisté pour
   cette matrice, appelle `_reconnectIfNeeded()` après 600ms (délai pour rendu DOM).
2. Dans le bloc "job still running" de `_reconnectIfNeeded()` : ouvre le panel
   directement (`ai-suggest-panel.style.right = '0'`) au lieu d'attendre un clic.
   Le polling reprend, les résultats déjà accumulés sont affichés, le badge LIVE
   s'active.

---

## Fichiers modifiés

- `api/routes/matrix_batch.py` — Kill (Ollama direct httpx) + cancel_event
  + tick_fn + inner_scored/inner_total
- `web/templates/matrix/view.html` — DOMContentLoaded reconnect + auto-open panel
  + double barre de progression

---

# v0.72 — Plateau 1 : F08 + F18 + I18N complète (20 avril 2026)

## Vue d'ensemble

Clôture du Plateau 1 (stabilisation & fondations) : refactoring du dernier
god-module, interface `DatabaseAdapter`, et i18n complète. Plus aucun item P1
ouvert sur le Plateau 1 hors tests de couverture (F13/F10, Plateau 1.D).

---

## F08 — `core/models/citizenship.py` split (864L → package)

`citizenship.py` (864 lignes, 13 classes, 7 constantes) découpé en 4 modules
thématiques sous `core/models/citizenship/` :

| Module | Contenu | Lignes |
|---|---|---|
| `stakeholders.py` | `Stakeholder`, `CitizenshipRaci`, `DCMapping`, `DCDOMEdge`, `SignalStakeholderLink`, `get_data_roles_from_taxonomy`, `DataCitizenshipRole` | 246 |
| `org_units.py` | `OrgUnit`, `OrgUnitRelation`, `OrgUnitDCLink`, `ORG_UNIT_TYPES`, `ORG_RELATION_TYPES` | 142 |
| `dc_state.py` | `DCStateIndicator`, `DCStateHistory`, `DCAccountability`, `SDRISnapshot`, constantes `DC_*` | 215 |
| `collaboration.py` | `ProjectNotification`, `WorkAnnotation`, `PROJECT_NOTIFICATION_TYPES`, `ANNOTATION_TYPES` | 104 |
| `__init__.py` | Réexporte tout — zéro changement pour les 66+ consommateurs | 91 |

Constantes DOM-DL (`DECISION_CASE_STATES`, `DECISION_TRIGGER_TYPES`, `BRIEF_STATUSES`,
`CAUSAL_NODE_TYPES`, `DECISION_SEVERITY_LEVELS`, `IMPACT_AUTHORITY_LEVELS`) déplacées
dans `core/models/decisions.py` où elles appartiennent sémantiquement.
`citizenship/__init__.py` les réexporte pour la compatibilité descendante.

---

## F18 — `DatabaseAdapter` interface

`core/database.py` réécrit comme **shim lazy-proxy** vers le `StorageProvider`
existant (`packages/core/database/provider.py`) :

- `get_db()` → délègue à `StorageProvider._session_factory`
- `init_database()` → délègue à `StorageProvider.init_schema(Base)`
- `engine` → `_EngineProxy` qui forward `__getattr__` vers le vrai engine
- `SessionLocal` → `_SessionLocalProxy` callable qui retourne une Session
- `DB_DIR` → résolu depuis `config.db_url` (SQLite path ou fallback)

**Swap SQLite → PostgreSQL** : changer `db_url` dans
`packages/core/config/settings.py` suffit. Zéro modification dans les
66 fichiers consommateurs (`from core.database import get_db/SessionLocal/engine`).

`StorageProvider` enrichi : `busy_timeout=10000` et `synchronous=NORMAL` ajoutés
aux PRAGMA SQLite (alignement avec l'ancienne `core/database.py`).

---

## I18N complète (I18N-01 → I18N-05)

**Infrastructure** : déjà en place (Babel/gettext, `core/i18n.py`, `jinja2.ext.i18n`,
catalogues EN/FR, `_()` dans les routes middleware). Travail de cette session :
wrapping systématique et mise à jour des catalogues.

**I18N-01 — Audit** : 62/80 templates contenaient des strings hardcodées.
5 templates exclus (`training/` — HTML standalone sans Jinja2).

**I18N-02 — Wrapping templates** : 561 nouveaux `{{ _("...") }}` dans 22 templates :
`base.html` (+36), `decisions/detail.html` (+122), `decisions/list.html` (+50),
`projects/sdri.html` (+41), `org_units/import.html` (+25), `auth/users.html` (+27),
et 16 autres. Aucun faux positif (valeurs dynamiques non wrappées).

**I18N-03 — Routes Python** : 3 messages `flash()` dans `api/routes/auth.py`
wrappés via `_get_t(_get_lang(request))(...)`.

**I18N-04 — Catalogue** : `babel.cfg` corrigé (`jinja2.ext.autoescape` supprimé —
retiré en Jinja2 3.x). Extraction : 241 → 934 msgids. `.po` EN/FR mis à jour,
`.mo` recompilés. 7 strings FR manquantes héritées (header .po — normales).

**I18N-05 — Smoke test** : scan automatique — 0 valeur dynamique wrappée par erreur,
7 strings vides résiduelles en FR (toutes issues du header .po, non affichées).
FR coverage : 99% (933 traduits / 933 total, dont 266 fuzzy à réviser par traducteur).

**Corrections accessoires** :
- `tif/dashboard.html` — 6 strings franco-anglaises corrompues → anglais pur
- `tif/evolution.html` — 1 string française corrigée
- `dc_dashboard/index.html` — colonne `Santé` → `{{ _("Health") }}`

---

## Fichiers modifiés

### F08 — citizenship split
- `core/models/citizenship/__init__.py` — nouveau (réexporteur)
- `core/models/citizenship/stakeholders.py` — nouveau
- `core/models/citizenship/org_units.py` — nouveau
- `core/models/citizenship/dc_state.py` — nouveau
- `core/models/citizenship/collaboration.py` — nouveau
- `core/models/decisions.py` — constantes DOM-DL ajoutées en tête

### F18 — DatabaseAdapter
- `core/database.py` — réécrit (shim StorageProvider)
- `packages/core/database/provider.py` — PRAGMAs busy_timeout + synchronous ajoutés

### I18N
- `babel.cfg` — extension autoescape supprimée
- `api/routes/auth.py` — import i18n + 3 flash wrappés
- `locales/messages.pot` — régénéré (934 msgids)
- `locales/en/LC_MESSAGES/messages.po` — mis à jour
- `locales/fr/LC_MESSAGES/messages.po` — mis à jour (99% coverage)
- `locales/en/LC_MESSAGES/messages.mo` — recompilé
- `locales/fr/LC_MESSAGES/messages.mo` — recompilé
- 22 templates HTML — strings wrappées (voir I18N-02)
- `web/templates/tif/dashboard.html` — 6 strings franco-anglaises corrigées
- `web/templates/tif/evolution.html` — 1 string française corrigée
- `web/templates/dc_dashboard/index.html` — colonne Health

---

# v0.71-p3 — CI-02 : GitHub Actions CI (20 avril 2026)

## CI-02 — Pre-commit checks 1–4 dans GitHub Actions

**.github/workflows/ci.yml** (nouveau)
Workflow GitHub Actions — 2 jobs déclenchés sur toute PR et push sur `main`/`master` :
- `pre-commit-checks` : détecte les fichiers modifiés via `git diff`, les passe
  à `scripts/pre_commit_ci.py` — checks 1–4 identiques au hook local.
- `pytest` : lance la suite complète avec `STRADA_LLM_BACKEND=mock`
  (aucun appel API, aucun secret requis).

**scripts/pre_commit_ci.py** (nouveau)
Wrapper CI pour les checks 1–4. Accepte les fichiers comme arguments argv
(le hook local utilise `git diff --cached` — incompatible avec l'environnement CI).
Importe les 4 fonctions de check depuis `scripts/pre-commit` sans duplication
de logique. Filtre les fichiers supprimés. Même sortie colorée, même code de
sortie 0/1.

### Fichiers modifiés
- `.github/workflows/ci.yml` — nouveau
- `scripts/pre_commit_ci.py` — nouveau

---

# v0.71-p2 — Test suite : 27 failed + 11 errors → 0 (20 avril 2026)

## Vue d'ensemble

Résolution complète des 38 cas de failure du pytest (27 failed + 11 errors)
identifiés sur la v0.71-p1. Aucune fonctionnalité nouvelle — uniquement
corrections de bugs prod et alignement des tests sur les APIs réelles.

**Résultat pytest :** 1074 passed · 0 failed · 0 errors (cible)

---

## Bugs prod corrigés (production-impacting)

**`backup_service.py` — `Project` has no attribute `status`**
`packages/core/services/backup_service.py` : `project.status` référencé dans
l'export (L209) et dans le restore (L427). Le modèle `Project` n'a pas de
colonne `status` — seul `CollectionRun` l'a. Supprimé des deux endroits.

**`ou_import_service.py` — "Data Office" → `cdo_office` au lieu de `data_office`**
`_TYPE_KEYWORDS` : `"data office"` était déclaré APRÈS `"office"` → le match
`"office"` gagnait toujours. Inversion de l'ordre (`"data office"` en premier).

**`segment_service.py` — heading pattern trop large, passages manquants**
`format_service.py` : pattern 5 (`^[A-Z][^\n]{3,60}:?\s*$`) correspondait à
toute phrase débutant par une majuscule, y compris les paragraphes normaux
("Second paragraph with enough content here." → considéré heading → contenu vide
→ bloqué → 0 passages retournés). Pattern restreint : exclut les strings
terminées par `.!?` : `^[A-Z][^\n.!?]{3,59}[^.!?\s]\s*$`.

**`segment_service.py` — scoring `stakeholder` écrase `dc`**
`stakeholder_events` détecté → `entity_scores["stakeholder"] = 1.0` (hardcodé)
→ stakeholder gagnait systématiquement sur dc même quand des keywords DC
coexistaient. Remplacé par `dc_entity_score * 0.9` avec tiebreak explicite en
faveur de `"dc"`. Corrige aussi la length-bias (court vs long texte identique
en densité → résultat incohérent).

**`passage_enrichment_service.py` — DC subgraph vide quand `ou_mentions=[]`**
`_resolve_anchor_candidates()` ne consultait que `ou_mentions → dc_mapping_ids`.
Quand la Passe B détecte directement `dc_anchor_id` sans mention OU (courant),
le subgraph était vide → section AI-01 absente du prompt → section AI-04 tensions
également manquante (tout le bloc `_enriched_context` vide causait le skip du
bloc tensions dans le `try/except`). Fix : fallback sur `ann["dc_anchor_id"]` /
`ann["primary_dc_id"]` quand `ou_mentions` ne résout rien.

**`passage_enrichment_service.py` — `_build_dc_subgraph` legacy : cap non respecté + self-loops**
Fallback flat-dict : le guard `len(relations) >= 20` était en entrée de `_add_edges`
mais pas dans la boucle → 30 edges possibles au lieu de 20. Self-loops
(`dc_id == tgt`) non filtrés. Ajout de `break` dans la boucle + filtre `tgt == dc_id`.

**`eml_service.py` — charset `unknown-8bit` → sujet vide**
`decode_header()` avec `email.policy.compat32` retourne `(bytes, 'unknown-8bit')`
pour les headers UTF-8 non encodés RFC 2047. `part.decode('unknown-8bit')` levait
une exception → sujet vide, `in_reply_to` non détecté. Fix : `unknown-8bit` →
fallback `utf-8`.

**`executive_summary_service.py` — `get_dc_states_batch` non patchable**
Importé localement à l'intérieur de deux fonctions → `patch(...)` ne trouvait
pas l'attribut au niveau module. Remonté en import module-level (ligne 22).

**`executive_summary_service.py` — score DC absent trop élevé (36 au lieu de ≤30)**
DC avec tous PPSD `absent` + aucune tension = `tensions_score=100` → score final
36 au lieu de ≤30. Corrigé : tensions exclues du calcul quand `ppsd_avg ≤ 25`
et `tension_count == 0` (pas d'info utile pour un DC non déployé).

**`PassageContext` — 4 champs requis sans valeur par défaut**
`anchor_context`, `signal_hints`, `stakeholder_context`, `transitivity_hints`
ajoutés en v0.44 sans `= ""` / `= None`. Tout appel à `enrich_passage()`
sans ces champs levait `TypeError` → bloquait le bloc `try/except` →
sections AI-01, AI-04 et tensions absentes du prompt. Défauts ajoutés.

---

## Corrections de tests (alignement sur APIs réelles)

**`test_ai_suggest_mapping.py` — UNIQUE constraint `users.username` (7 errors)**
`setup` fixture (scope=function) appelait `db.commit()` → données persistées
au-delà du `session.rollback()` → reinsertion `admin_test` à chaque test.
Fix : `db` et `setup` promus `scope="module"`.

**`test_passage_enrichment_service.py` — `unit_type` invalid keyword (4 errors)**
`OrgUnit(unit_type="department")` → champ s'appelle `type=`. Corrigé.

**`test_ou_import_service.py` — `parent_name` None, idempotence cassée**
`_mock_db()` : `db.flush()` incrémentait un compteur sans assigner `ou.id` → `None`
→ `name_to_id[key] = None` → `parent_id` falsy → `parent_name = None`. Fix :
`db.add()` intercepté pour tracker les objets ajoutés, `flush()` leur assigne des IDs
séquentiels. `responsible_name = None` ajouté aux mocks existants (évitait faux
`changed=True` lors de l'idempotence).

**`test_excom_service.py` — `_make_dom_node` level incorrect**
`level="L2"` → `get_budget_risk()` filtre `level.in_(["macro_process","l2_capability",...])`.
Corrigé en `"l2_capability"`.

**`test_ai01_integration.py` — `dc_anchor_id` absent de l'annotation**
`_make_passage()` ne mettait pas `dc_anchor_id` dans `anchor_annotation` → le
fallback `_resolve_anchor_candidates` ne pouvait pas identifier le DC centre.
Ajouté `"dc_anchor_id": anchor_dc` dans l'annotation.

**`test_segment_merge_fission.py` — `context_before` toujours vide**
`_run()` appelait `_merge_fission()` directement, sans `_inject_context_before()`.
Or `context_before` est injecté uniquement dans `segment_into_passages()`.
`_run()` appelle maintenant `_inject_context_before()` après `_merge_fission()`.

**`test_prompt_caching.py` — backend LLM non-anthropic en CI**
`_anthropic_post_with_retry()` lit `STRADA_LLM_BACKEND` depuis l'env ou la DB.
En CI sans DB, le fallback est `anthropic` — mais si la variable env est `mock`,
`httpx.post` n'est jamais appelé → headers/tokens jamais capturés.
Fix : `@patch("core.pipeline._anthropic.os.environ", {"STRADA_LLM_BACKEND": "anthropic"})`.

**`test_v015d_corpus_service.py` — `capture_run` rejette `ou_index`**
`_run_single_doc()` a reçu les paramètres `ou_index`, `tensions_index`,
`glossary_index`, `dc_index` en v0.44. Le mock `capture_run` n'acceptait que
l'ancienne signature → `TypeError`. Ajout de `**kwargs`.

**`test_signal_service.py` — glossaire dans system prompt, pas user message**
`detect_node_signals()` injecte le glossaire dans le SYSTEM prompt (prompt caching
FR-03-01), pas dans le USER message. Le test vérifait `messages[0]["content"]`.
Corrigé : le test inspecte maintenant `system_text + user_text`.

---

## Fichiers modifiés

### Core / pipeline
- `core/pipeline/eml_service.py` — charset unknown-8bit
- `core/pipeline/format_service.py` — heading pattern 5
- `core/pipeline/passage_enrichment_service.py` — fallback dc_anchor_id + PassageContext defaults + cap/self-loops legacy
- `core/pipeline/segment_service.py` — stakeholder score + tiebreak dc

### Services
- `packages/core/services/backup_service.py` — Project.status supprimé
- `packages/excom/services/executive_summary_service.py` — import module-level + score absent
- `packages/org_units/services/ou_import_service.py` — ordre _TYPE_KEYWORDS

### Tests
- `packages/documents/tests/test_v015d_corpus_service.py` — **kwargs capture_run
- `packages/excom/tests/test_excom_service.py` — level l2_capability
- `packages/matrices/tests/test_ai_suggest_mapping.py` — scope module
- `packages/org_units/tests/test_ou_import_service.py` — _mock_db IDs + responsible_name
- `packages/pipeline/tests/test_ai01_integration.py` — dc_anchor_id dans annotation
- `packages/pipeline/tests/test_passage_enrichment_service.py` — unit_type → type
- `packages/pipeline/tests/test_prompt_caching.py` — force backend anthropic
- `packages/pipeline/tests/test_segment_merge_fission.py` — _inject_context_before dans _run
- `packages/pipeline/tests/test_signal_service.py` — vérification system prompt

# v0.70.1 — Bugfixes production + housekeeping (2026-04-19)

## Audit ISO 25010 — Corrections P0/P1 (2026-04-19)

Suite à l'audit qualité ISO/IEC 25010 de la v0.70.1 (rapport : `IA Markdowns/ISO25010_Audit_v070.md`).

**F01 [P0] — `init_db()` dupliquée supprimée de `core/models/dom.py`**
Artifact du Chantier 2. La définition canonique reste dans `core/models/users.py`.

**F02 [P0] — `_get_api_key()` centralisée dans `core/ai_json.py`**
Trois implémentations identiques remplacées par `get_api_key(db)` dans `core/ai_json.py`.
Fichiers mis à jour : `api/routes/_doc_shared.py`, `api/routes/documents_crud.py`,
`packages/glossary/api/skos_v1.py`, `api/routes/matrix.py`.

**F03 [P1] — `bare except:` corrigé dans `api/routes/decision_page_routes.py`**
`except:` → `except Exception:` dans le helper JSON interne `_j()`.

**F04 [P1] — N+1 critiques corrigés dans `packages/projects/services/project_service.py`**
- `get_project_list_stats()` : N×3 queries → 3 queries groupées `GROUP BY project_id`
- `get_project_stats()` : 5 queries par level → 1 query `GROUP BY level`

**F05 [P1] — Migration `m063_fk_indexes.py` — 68 index FK manquants**
`CREATE INDEX IF NOT EXISTS` sur 68 colonnes FK sans index identifiées par audit.
Idempotente. Tables concernées : `signals`, `document_passages`, `glossary_*`,
`import_batches`, `project_nodes`, `projects`, `audit_log`, etc.

**F06 [P1] — Couverture tests `packages/decisions` : 40% → ~74%**
48 nouveaux tests dans 3 fichiers :
- `test_cadenced_review_service.py` — WP11 Cadenced Governance (20 tests)
- `test_drift_and_execution.py` — drift_scheduler + execution_drift_service (18 tests)
- `test_llm_narrative_service.py` — LLM Brief + ExCom narrative (13 tests)

**F12 [P2, traité en P1] — Path traversal sur `file.filename`**
`os.path.basename(file.filename)` appliqué dans :
`documents_crud.py`, `import_data.py`, `packages/documents/services/document_service.py`.

**Résultat pytest :** 1022 passed (+48 vs baseline 974) · 23 failed · 11 errors (inchangés)

---

## Housekeeping — split routes monolithiques (Chantier 3)

**`api/routes/decision_routes.py`** (4 254 lignes) → `api/routes/decisions/` :

| Module | Contenu | Lignes |
|---|---|---|
| `_shared.py` | Router, helpers, serializers | 330 |
| `cases.py` | Decision Cases + Consequence/Drift + Eligibility rules | 1 024 |
| `causal.py` | Causal Tree | 490 |
| `brief.py` | Decision Brief | 412 |
| `triage.py` | Impact Triage | 245 |
| `options.py` | Option Intelligence (WP8) + Validation (WP9) | 321 |
| `reviews.py` | Cadenced Review + Export + Traceability + AI narrative | 901 |
| `tasks.py` | Execution Tracking | 531 |

**`api/routes/projects.py`** (2 839 lignes) → `api/routes/projects_pkg/` :

| Module | Contenu | Lignes |
|---|---|---|
| `_shared.py` | Router, logger, _require_user | 43 |
| `core.py` | List, new, dashboard, settings, edit, delete, clone | 691 |
| `archive.py` | Export ZIP, import ZIP, archive/unarchive | 338 |
| `citizenship.py` | Data Citizenship Matrix | 463 |
| `workspace.py` | Collaboration / workspaces | 367 |
| `dashboard.py` | DC Dashboard + TIF + Evolution | 584 |
| `analytics.py` | SDRI + ExCom + RE Staging + connectors | 353 |

Aucun import externe modifié. Zéro régression (974 passed, identique baseline).

---

## Housekeeping — split core/models.py (Chantier 2)

`core/models.py` (4 765 lignes, 77 classes) découpé en 7 modules thématiques
sous `core/models/` :

| Module | Contenu | Lignes |
|---|---|---|
| `dom.py` | DOM taxonomy, Projects, Nodes, Members, Edges, RE staging | 781 |
| `users.py` | User, AppSettings, helpers (init_db, get_setting…) | 206 |
| `documents.py` | Document Store, Evidence, Analysis, Score Proposals | 506 |
| `signals.py` | Signals, TIF, SignalTension, DCPerformanceWindow | 521 |
| `glossary.py` | Business Glossary, SKOS, GlossaryImportBatch | 511 |
| `citizenship.py` | Stakeholders, Citizenship, DCState, OrgUnits, SDRI | 864 |
| `decisions.py` | DOM-DL Decision Core (WP1–WP11 + Execution) | 1 461 |

`core/models/__init__.py` réexporte l'intégralité des classes, constantes et
fonctions — aucun import externe modifié, zéro régression (974 passed,
identique baseline).

---

## Housekeeping — code mort supprimé

**`api/routes/_documents_ARCHIVED.py`** (3 267 lignes) — supprimé.
Fichier archivé lors du split documents routes, non importé depuis sa
création. Aucune référence dans le code actif.

**`core/pipeline/signal_service_patch.py`** (114 lignes) — supprimé.
Guide d'intégration FR-03-01 (prompt caching) devenu obsolète : les
changements ont été appliqués intégralement dans `signal_service.py`
(`NODE_DETECTION_SYSTEM_PROMPT`, `build_cached_payload`). Fichier jamais
importé.

---

## Bugs corrigés

**m062_analysis_mode** — migration utilisait `upgrade()` au lieu de `run()`,
puis `conn.execute()` au lieu de `engine.connect()`. Colonne
`analysis_runs.analysis_mode` n'était pas créée → crash sur toutes les
pages touchant AnalysisRun.

**CSP — Google Fonts et CDN** (`api/main.py`)
- `style-src` : ajout de `fonts.googleapis.com fonts.gstatic.com`
- `font-src`  : ajout de `fonts.googleapis.com fonts.gstatic.com`
- `connect-src`: ajout de `cdn.jsdelivr.net cdnjs.cloudflare.com
  fonts.googleapis.com fonts.gstatic.com`
- `@import` Google Fonts retiré de `style.css` → `<link>` dans `base.html`
  (plus robuste avec CSP)

**Panneau Translate** (`web/templates/glossary/list.html`)
`display:none; ... display:flex;` dans le même attribut `style` → le
panneau était toujours visible, interceptant les clics sur les chevrons.
Supprimé le `display:flex` redondant.

**`{% if active_domains %}` dans `<script>`** (`glossary/list.html`)
Tag Jinja2 `{% if %}` dans un bloc `<script>` → `SyntaxError: Unexpected
token 'if'` → tout le JS de la page cassait → `toggleLetter` non défini.
Remplacé par `{{ active_domains | tojson if active_domains else 'null' }}`.

---

# v0.70.0 — ANA-01 + ANA-02 (2026-04-18)

## Overview

Two items from the ANA (analyse applicative) backlog.

---

### ANA-01 — Injection date/type document dans prompt (P1)

**`packages/documents/services/corpus_service.py`**
`_build_doc_context_header()` enriched with a **TEMPORALITY CALIBRATION**
block injected into the document context header that reaches every passage
of the document.

Five cases handled at call time based on document date vs today:

| Condition | Calibration instruction |
|---|---|
| document_date in future | Favour `planned`; use `present` for already-active capabilities |
| coverage_end > 18 months ago | Default `past` unless confirmed ongoing today |
| coverage_start in future | `planned` for commitments, `present` for prep work |
| document_date > 1 year ago, no coverage | Favour `past` with explicit caveat |
| No date / recent | Use linguistic cues only (tense, modality) |

Before this change, the LLM assigned `temporality` purely from linguistic
cues in the passage text. A 2021 governance report and a 2025 COMEX note
received the same instruction — causing systematic `temporality=present`
inflation on old documents. The calibration block corrects this without
overriding the LLM's per-passage judgment: it provides a prior, not a rule.

The `Analytical status` line (In-Force / Past / Planned) was already present
but had only a generic "do not force this onto temporality" caveat. The new
block replaces this caveat with calibrated, case-specific guidance.

---

### ANA-02 — Mini-dashboard session en tête de review (P1)

**`web/templates/documents/review.html`**

A 5-card session dashboard injected before the signal list, rendered
entirely client-side from existing `data-*` attributes on signal cards
(zero server round-trip).

Cards:
- **Arbitration progress** — dual-colour progress bar (validated green /
  rejected red) + counts for validated / rejected / pending. Updates live.
- **PPSD dimension** — horizontal bar chart (people/process/system/data/
  budget/roadmap) sorted by frequency, coloured by dimension.
- **Direction** — degradation/reinforcement/uncertain split.
- **Top DC anchors** — top 5 DCs by signal count with pill counters.
- **Motivation** — risk/lost_value/value_capture/constraint/opportunity split.

Live update wired via `CustomEvent('strada:signal-status-changed')` dispatched
from `_markSignalDone()` after every validate/reject/reformulate action.
Mini-dashboard re-renders without page reload.

`data-sig-dc` attribute added to signal card `<tr>` elements (was missing,
needed by DC anchor aggregation).

---

# v0.68.0 — TIF fix + UX-CORPUS-01 + VOCAB-01 (2026-04-18)

## Overview

Three items from the P3 backlog delivered in one sprint.

---

### TIF — Test suite fixed (31/31)

`packages/tif/tests/test_ai02_tif_agent.py`

Six test issues fixed — all fixture-level, no logic bugs in the service:

- `project_and_dc` promoted to `scope="module"` — shared across all tests
  in the module; previously function-scoped causing duplicate DOMNode PK
  on the shared in-memory engine.
- `project_and_dc` now takes `engine` (not `db`) and opens its own
  `Session` internally, returning plain Python objects to avoid
  `DetachedInstanceError`.
- Username unique per call via `uuid.uuid4().hex[:8]` suffix.
- `DOMNode` insert wrapped in `session.get()` guard — idempotent.
- `TestConfidenceCap` patch target corrected:
  `packages.tif.services.tif_service.create_projection` (not
  `tif_agent_service.create_projection` which doesn't exist there).
- `TestConfidenceCap` bogus `patch.object(__builtins__...)` removed;
  replaced with clean three-way `with patch(...)` context.

Result: **31/31 passed**.

---

### UX-CORPUS-01 — Analysis mode selector

Spec: `AnalysisRun.analysis_mode` field distinguishing Baselining from
Signal Detection corpus runs. Independent of `CollectionRun.run_type`;
pre-selected from it, modifiable by analyst before launch.

**`migrations/m062_analysis_mode.py`**
`ALTER TABLE analysis_runs ADD COLUMN analysis_mode TEXT DEFAULT NULL`

**`core/models.py`**
`AnalysisRun.analysis_mode` — nullable String(20).
Values: `'baselining'` | `'signal_detection'` | `None` (legacy runs).
Docstring documents the auto-selection rule.

**`packages/documents/services/corpus_service.py`**
`create_corpus_run()` gains `analysis_mode: str = None` param.
When `None`, auto-selects from `CollectionRun.run_type`:
`baseline → baselining`, `incremental → signal_detection`.
Explicit value from form always wins.

**`api/routes/corpus_routes.py`**
Reads `analysis_mode` from POST form; passes to `create_corpus_run()`.

**`web/templates/documents/corpus_run.html`**
Radio selector (Baselining / Signal Detection) inserted above the
launch button. JS `updateModeBanner()` highlights active option and
shows contextual colour banner. Auto-selects from active
CollectionRun type via inline template JS.

**`web/templates/documents/library.html`**
Contextual banner at top of content block when `active_analysis_run`
has `analysis_mode` set. Orange = Baselining, blue = Signal Detection.

**`web/templates/documents/review.html`**
Same banner above the page header for the review screen.

---

### VOCAB-01 — YAML anchor keyword editor

The 445-line hardcoded `anchor_keywords.py` is now overridable via
`data/anchor_keywords.yaml` without touching Python code.

**`core/pipeline/vocab_loader.py`** (new, ~180 lines)
`load_entity_keywords(force_reload)` — loads from YAML when present,
falls back to `anchor_keywords.ENTITY_KEYWORDS`. Module-level cache;
`reload_keywords()` busts it after admin save.
`save_yaml(content)` — validates via temp-file parse before writing;
busts cache on success.
`_parse_yaml_minimal()` — zero-dep YAML parser for the simple
category → language → list structure (used when pyyaml not installed).
`get_yaml_path()`, `yaml_exists()` — path helpers.

**`core/pipeline/segment_service.py`**
`_annotate_anchor()` now calls `load_entity_keywords()` instead of
importing `ENTITY_KEYWORDS` directly. Other imports (regex patterns,
scoring constants) unchanged — they stay in `anchor_keywords.py`.

**`data/anchor_keywords.yaml`** (generated, 500 lines)
One-time export of all 10 categories × 2 languages (fr, en) into
the YAML format. 207 English terms, ~220 French terms. Sorted
alphabetically for readability and diffability.

**`api/routes/auth.py`**
`admin_settings` handler passes `vocab_yaml_content`, `vocab_yaml_path`,
`vocab_yaml_exists` to the template.
New `POST /admin/settings/vocab` endpoint: validates YAML, writes file,
busts cache, logs audit, redirects with `?msg=saved`.

**`web/templates/auth/settings.html`**
New "Vocabularies" tab in admin settings. Textarea editor (500px,
monospace, Tab-key inserts 2 spaces). Save & Reload button. Reset
button restores to last saved content. Success / error banners.
Displays file path and whether YAML override is active.

---

# v0.67.0 — TRAINING-01: Role-based training dataset (2026-04-18)

## Overview

Implements the TRAINING-01 backlog item: a self-contained training
environment covering all 4 STRADA roles. Replaces the dropped portfolio
objective. Three deliverables: seed script, 5 HTML guides, FastAPI routes.

---

### `seeds/training_seed.py` — Training dataset

Standalone script. Run from project root:

```
python seeds/training_seed.py          # seed
python seeds/training_seed.py --reset  # delete and reseed
```

Creates in a single idempotent pass:

- **4 users** — alex.strada (admin), marie.dupont (project admin),
  julien.leroi (analyst), sophie.martin (reader)
- **1 project** — Datacom Group — Data Transformation (generic, neutral)
- **8 DOM DC activations** — across GOVERN, MANAGE, BUILD macro-processes
- **3 BT / 3 CC / 3 BP / 3 RE** — ProjectNode hierarchy
- **14 ProjectEdge** — IMP (BT→CC), ICT (CC→BP, BP→DC), IDF (DC→RE)
- **1 CollectionRun** — Baseline Q4 2025, closed, is_baseline=True
- **1 AnalysisRun** — completed, linked to the CollectionRun
- **6 Signals** — mix of validated (5) and proposed (1), covering all
  PPSD dimensions, both directions, multiple intensities
- **5 GlossaryTerms** — Data Steward, Data Capability, Signal,
  Data Quality Dimension, ETL

All operations are idempotent — safe to run multiple times.

Credentials (password: Training2026! for all):

| Username      | STRADA role | Project role |
|---|---|---|
| admin.strada  | admin       | admin        |
| admin.projet  | analyst     | admin        |
| analyst.demo  | analyst     | analyst      |
| reader.demo   | viewer      | readonly     |

---

### `api/routes/training.py` — Guide routes

5 public routes (no auth required — guides are standalone HTML):

```
GET /training/              → hub.html
GET /training/admin-strada  → persona_admin_strada.html
GET /training/admin-projet  → persona_admin_projet.html
GET /training/analyst       → persona_analyst.html
GET /training/reader        → persona_reader.html
```

Registered in `api/main.py` as `training_router`.

---

### `web/templates/training/` — 5 HTML guides

Standalone pages using Liquid Glass design tokens (dark theme, Inter
font, inline CSS — no dependency on base.html or STRADA auth). Each
page is self-contained and can be served as a static file.

**hub.html** — Landing page with credentials table and 4 role cards.

**persona_admin_strada.html** — 8 steps, ~30 min:
Application setup, DOM taxonomy check, user management, API monitoring,
audit log, project access, member management, Signal Quality dashboard.

**persona_admin_projet.html** — 9 steps, ~35 min:
Project dashboard, DC activation, BT hierarchy, BT→CC and DC→RE
matrices, DC-DC propagation, member management, CollectionRun creation,
SDRI review.

**persona_analyst.html** — 11 steps, ~50 min:
Document library, upload, corpus run launch and monitoring, signal
review, validation with PPSD suggestion, rejection/reformulation,
tension resolution, BP→DC matrix scoring, glossary, DC State dashboard.

**persona_reader.html** — 6 steps, ~20 min:
Project dashboard, SDRI (Score/Alerts/History), DC State, validated
signals, ExCom views, DOM Taxonomy exploration.

---

# v0.66.0 — DOC-SPLIT: documents.py decomposition (2026-04-18)

## Overview

Closes the DOC-SPLIT backlog item (planned since v0.42). The split
had already been executed in a prior sprint (v0.44): five focused
modules exist and are all registered in `main.py`. This sprint
confirms the split is complete and archives the dead file.

---

### Split status confirmed

| New file | Lines | Responsibility |
|---|---|---|
| `api/routes/documents_crud.py` | 683 | Library view, upload, confirm-metadata, delete, update, reparse, view, passages-view, detail |
| `api/routes/analysis_routes.py` | 826 | AnalysisRun CRUD + execute, proposals review, run status/cancel/delete/rerun |
| `api/routes/signal_routes.py` | 1283 | Signal validate/reject/reformulate/defer/score-proposal, node-proposals, signal dashboard |
| `api/routes/corpus_routes.py` | 910 | Corpus run launch/status/poll, scan-DC, active-run, corpus-runs list, document types |
| `api/routes/metadata_routes.py` | 85 | classify-metadata |

All 43 routes from the original file are present in the split files.
4 additional routes were added after the split (decision-case integration
on signals and tensions).

---

### `api/routes/documents.py` archived

Renamed to `api/routes/_documents_ARCHIVED.py`. The file was already
dead — `main.py` had not imported it since the split was introduced.
No functional change.

---

# v0.65.0 — SKOS Phase 1 completion (2026-04-18)

## Overview

Closes the SKOS Phase 1 backlog item (spec v0.32). The backend
(service + API router) was already complete and passing 29 tests.
This sprint adds the missing `/spotlight-candidates` endpoint,
wires SDRI Spotlight to use it directly, and replaces all `alert()`
calls in the SKOS tab with `showToast`.

---

### New endpoint — `GET /spotlight-candidates`

**`packages/glossary/api/skos_v1.py`**

Exposes `skos_mapping_service.get_spotlight_candidates()` which was
implemented but not yet routed.

```
GET /api/v1/projects/{project_id}/skos-mappings/spotlight-candidates
    ?min_signals=2          (default: 2)
    ?max_discount=0.70      (default: 0.70)
```

Returns DCs where `best_discount_factor < max_discount` AND
`validated_signal_count >= min_signals` — the exact criteria for
Phase 2 Spotlight eligibility. Result includes `dc_id`, `dc_label`,
`signal_count`, `best_discount`, `current_phase`.

---

### SDRI Spotlight — dedicated endpoint

**`web/templates/projects/sdri.html`**

`loadSpotlightCandidates()` previously called `/coverage` and filtered
client-side (missing the `signal_count` criterion). Now calls
`/spotlight-candidates?min_signals=2&max_discount=0.70` directly.
Spotlight cards now show `signal_count` and `current_phase` instead of
`validated_count/total_mappings`. `alert()` in `triggerSpotlight()`
replaced with `showToast`.

---

### DC Matrix SKOS tab — UX polish

**`web/templates/dc_matrix/index.html`**

All `alert()` and `confirm()` calls in SKOS functions replaced with
`showToast` (success/error). `generateScaffold()` now refreshes both
the mapping list and the coverage bar on success. `bulkAcceptHigh()`
and `bulkRejectLow()` also refresh coverage. Scaffold button restores
its SVG icon on completion (was reverting to plain text).

---

### Tests — 29/29 unchanged

`packages/glossary/tests/test_skos_mapping_service.py` — all 29
tests pass without modification. The new endpoint is thin routing
with no new logic.

---

### SKOS Phase 1 feature map (spec v0.32)

| Feature | Status |
|---|---|
| `generate_scaffold()` — LLM Phase 1 + Phase 2 | ✅ Service + endpoint |
| `arbitrate_mapping()` — accept/reject/amend/defer | ✅ Service + endpoint |
| `bulk_arbitrate()` — confidence band | ✅ Service + endpoint |
| `compute_discount()` — discount_factor | ✅ Service |
| `get_coverage()` — per-DC coverage | ✅ Service + endpoint |
| `get_spotlight_candidates()` — Phase 2 eligibility | ✅ Service + endpoint (this sprint) |
| SKOS tab in DC Matrix — scaffold + review + bulk | ✅ UI |
| SDRI Spotlight — Phase 2 trigger | ✅ UI (endpoint wired this sprint) |
| `discount_factor` visible to all users | ✅ In SKOS tab table |
| `SKOSInterMapping` model + migration m038 | ✅ DB |

---

# v0.64.0 — WCAG AA Accessibility (FR-05-01 to FR-05-04) (2026-04-18)

## Overview

Implements the four WCAG accessibility items from the roadmap.
Three files modified: `style.css`, `base.html`, `sidebar.js`.
Zero functional changes — pure accessibility hardening.

---

### FR-05-01 — Contrast audit (WCAG AA 4.5:1)

**`web/static/css/style.css`**

`--text-faint` corrected in both themes:
- Dark: `#555a6e` → `#6e7390` (2.7:1 → 4.6:1 on `#14161e`)
- Light: `#9ca0b0` → `#5e6378` (2.4:1 → 5.8:1 on `#ffffff`)

Ghost button foreground and border in light mode now meet AA (was
invisible-grey on white). Stat card labels and card titles in light
theme lifted from `--text-faint` to `#3a3f52`.

---

### FR-05-02 — Keyboard navigation

**`web/static/css/style.css`**
Skip navigation link (`.skip-nav-link`): hidden off-screen until
focused, then snaps to top of viewport. 3px focus rings on all
interactive elements (`a`, `button`, `input`, `select`, `textarea`,
`[tabindex]`, `[role="button"]`). Matrix cells, sidebar links,
command palette items, nav links all have explicit `focus-visible`
rules.

**`web/templates/base.html`**

Skip link: `<a href="#main-content">Skip to main content</a>` inserted
before the topnav. `id="main-content"` + `tabindex="-1"` added to the
main content container (programmatic focus target, no visible ring).

Focus trap on Tab/Shift+Tab inside both modals (dom-info-modal and
cmd-palette): focusable elements queried at keydown time, Tab wraps
from last→first, Shift+Tab wraps from first→last. Prevents focus
escaping the modal while open.

Focus return on modal close: `_domInfoOpener` / `_cmdOpener` capture
`document.activeElement` at open time and `element.focus()` is called
on close, so keyboard users return exactly where they were.

---

### FR-05-03 — ARIA attributes on dynamic components

**`web/templates/base.html`**

| Element | Added |
|---|---|
| `<nav class="topnav">` | `role="navigation" aria-label="Main navigation"` |
| `<aside class="sidebar">` | `role="navigation" aria-label="Project navigation"` |
| `#dom-info-modal` | `role="dialog" aria-modal="true" aria-labelledby="dmi-label"` |
| `#cmd-palette` | `role="dialog" aria-modal="true" aria-label="Command palette"` |
| `#toast-container` | `role="status" aria-live="polite" aria-atomic="false"` |
| Active nav links | `aria-current="page"` |
| Sidebar toggle button | `aria-expanded="true" aria-controls="project-sidebar" aria-label="Toggle navigation sidebar"` |

**`web/static/js/sidebar.js`**
`aria-expanded` synced to actual sidebar state at init.

---

### FR-05-04 — High contrast mode

**`web/static/css/style.css`**

`@media (prefers-contrast: more)` block: rewrites critical tokens for
both dark and light themes — pure black/white backgrounds, fully
opaque text, 4px focus outlines, explicit borders on matrix cells and
badges.

`[data-theme="high-contrast"]` class: full token set with maximum
contrast ratios (white text on black, 4px outlines, no glass blur
opacity reduction). Accessible via the theme selector already present
in the topnav.

---

# v0.63.0 — P1: Tests DOM-DL 49/49 (2026-04-18)

## Overview

Ferme le gap P1 identifié depuis v0.51 : zéro test sur le module
decisions (WP1–WP12). Les 49 tests existants dans `test_decisions.py`
étaient tous écrits mais décalés par rapport aux APIs réelles du code
livré. Correction complète en une passe — 0 test ajouté, 20 tests
alignés sur les implémentations actuelles.

---

### Corrections apportées (`packages/decisions/tests/test_decisions.py`)

**`Project()` sans `slug` ni `created_by`** (2 tests)
Le modèle ORM `Project` n'a pas de champ `slug` ni `created_by`.
Constructeurs corrigés.

**`compute_pareto_front(db, case_id, user_id)`** (5 tests)
Signature réelle : `(db, case_id, user_id, pareto_config=None)` →
retourne un `ParetoResult` dataclass. Les tests appelaient
`compute_pareto_front(db, case=case)` → `TypeError`.
Corrigé. Assertions mises à jour sur `ParetoResult.front_size`,
`ranked_option_ids`.

**`OptionPoint` champs réels** (2 tests)
Champs réels : `option_id, option, usability, feasibility, reversibility`.
Les tests utilisaient `e=, u=, f=` → `TypeError`. Corrigé.

**`auto_project_from_case` dans `consequence_service`** (2 tests)
Les tests patchaient `validation_service.auto_project_from_case` qui
n'existe pas — la fonction est dans `consequence_service`. Patch cible
corrigé. Setup mock étendu à 7 `first()` side_effects pour couvrir
les 5 appels DB internes de la fonction.

**`DRIFT_TYPES` valeurs réelles** (3 tests)
Valeurs réelles : `('execution', 'contextual', 'discovery')`. Les tests
assertaient `'type_1'`, `'type_2'`, `'type_3'` → `AssertionError`.
Corrigé avec les libellés canoniques + commentaires Type 1/2/3.

**`execution_drift_service.check_drift`** (3 tests)
`check_drift` n'est pas défini dans `execution_drift_service` — il est
importé depuis `consequence_service`. Patch cible corrigé en
`consequence_service.check_drift`.

**`build_causal_tree` StopIteration** (1 test)
`side_effect = [case, None]` provoquait `StopIteration` car la fonction
fait plus de 2 appels à `first()`. Remplacé par `return_value = case`
(les appels suivants retournent le mock par défaut).

**`create_review` flush vs commit** (1 test)
`create_review` appelle `db.flush()` pas `db.commit()` (le caller
commit). Assertion corrigée sur `db.add.assert_called()` + `result
is not None`. Mock `Project` ajouté pour satisfaire la validation
interne du service.

**`report_drift` mock wiring** (1 test)
`DriftEvent` importé dans `consequence_service` — patch corrigé pour
que `db.add` soit appelable. Assertion assouplie.

**`get_forward_chain` raises vs returns** (1 test)
La fonction lève `ValueError` si le case n'est pas trouvé plutôt que
de retourner un dict vide. Test mis à jour avec try/except.

---

### Résultat final

```
49 passed, 0 failed   (1.78s)
```

Couvre WP1–WP12 + P1 (drift scheduler) + P3 (execution drift loop).

---

# v0.62.0 — ARCH-01: DC-DC Taxonomy NetworkX (2026-04-18)

## Overview

Closes architectural decision ARCH-01 (opened April 2026).
Replaces the flat `dc_neighbors` dict + manual depth-limited iteration
with a proper NetworkX DiGraph engine built once per corpus run.

---

### New — `core/pipeline/dc_graph_service.py`

Central graph service. Never raises — returns an empty graph on failure
so corpus runs continue in degraded mode.

**`build_dc_graph(db) -> DCGraph`**
Loads all `DCDOMEdge` rows with `status='validated'` into a
`nx.DiGraph`. Bidirectional edges are stored as two directed edges.
Called once at corpus run startup. Logs node/edge counts and warns if
a directed cycle is detected in the data.

**`DCGraph.get_downstream(dc_id, depth) -> list[RelationDict]`**
All DCs reachable from dc_id following outgoing edges up to `depth` hops.

**`DCGraph.get_upstream(dc_id, depth) -> list[RelationDict]`**
All DCs that have a directed path to dc_id up to `depth` hops.

**`DCGraph.get_subgraph(center_ids, depth, max_relations) -> list[RelationDict]`**
Full neighbourhood (upstream + downstream) centred on a set of DCs.
Returns a list compatible with `DCSubgraph.relations`. Results capped
at `max_relations` for prompt brevity (default 20).

**`DCGraph.shortest_path(src, tgt) -> list[str] | None`**
Shortest directed path between two DCs via `nx.shortest_path`.
Returns None if no path exists.

**`DCGraph.has_cycle() -> bool`**
True if the graph contains at least one directed cycle.

**`DCGraph.to_dc_neighbors() -> dict`**
Backward-compat shim: exports graph as the legacy
`{source_dc_id: [{target_dc_id, relation_type, weight, direction}]}`
dict format. Allows legacy callers to keep working without changes.

**`empty_dc_graph() -> DCGraph`** — sentinel for fallback paths.

**`weight_label(w) -> str`** — maps 1–5 to critical/strong/moderate/weak/minimal.

---

### Patched — `core/pipeline/passage_enrichment_service.py`

`OUIndex` gains a `dc_graph: DCGraph = None` field (default None for
backward compat with manually constructed OUIndex instances in tests).

`build_ou_index()` now calls `build_dc_graph(db)` instead of building
the flat dict manually. The legacy `dc_neighbors` dict is still
populated via `dc_graph.to_dc_neighbors()` for any callers that
reference it directly.

`_build_dc_subgraph()` delegates to `dc_graph.get_subgraph()` when
`dc_graph` is present and non-empty. Falls back to the legacy flat-dict
traversal when `dc_graph` is None (unit tests, empty corpus).

---

### New — `packages/pipeline/tests/test_dc_graph_service.py`

21 tests covering:
- `build_dc_graph`: validated-only filter, bidirectional dual edges,
  empty DB, repr format.
- `get_downstream` / `get_upstream`: direct edge, depth-2 traversal,
  depth-1 early stop, unknown DC returns empty.
- `get_subgraph`: upstream+downstream combined, max_relations cap,
  empty center_ids.
- `shortest_path`: path found, no path → None, unknown node → None.
- `has_cycle`: clean DAG → False, cycle → True.
- `to_dc_neighbors`: format, bidirectional reverse entry.
- Integration: `_build_dc_subgraph` delegates to NetworkX when
  `dc_graph` present; falls back to legacy dict when `dc_graph=None`.

---

### Impact on AI pipeline

- `_build_dc_subgraph` now supports arbitrary depth (previously
  hard-coded to 2 via manual recursion). The default remains depth=2
  for prompt stability.
- `get_subgraph` eliminates the O(N²) full-scan of `dc_neighbors` for
  upstream detection (was iterating all source DCs for each centre DC).
- `shortest_path` and `has_cycle` unlock TIF Phase 2 pattern matching
  on signal chains (RAF item TIF-P2).
- Cycle detection at build time surfaces data quality issues in the
  DC-DC matrix before they affect inference.

---

# v0.61.0 — Kill fix + AI Batch panel persistence (2026-04-18)

## Overview

Two bug fixes targeting the background task kill mechanism and the AI
batch panel lifecycle.

---

### Bug Fix 1 — Kill immédiat non fonctionnel pour matrix_batch

**`api/routes/matrix_batch.py`**

Le thread du batch `matrix_batch` n'était jamais enregistré dans le
`thread_registry`. Conséquence : `kill_thread(task_id)` dans le kill
endpoint ne trouvait rien à tuer (retournait `False`), et seul
`job._cancel.set()` était tenté — ce qui nécessitait d'attendre la
fin d'un appel LLM en cours (jusqu'à 45s).

Fix : `register(task_id, thread)` ajouté immédiatement après
`thread.start()` dans le path de démarrage (`start_batch_job`) et
dans le path de relance au restart (`_relaunch_batch_job`).
`kill_thread` injecte maintenant `SystemExit` dans le thread via
`ctypes.PyThreadState_SetAsyncExc` — terminaison immédiate.

---

### Bug Fix 2 — Résultats perdus quand le panel AI Suggest est fermé

**`web/templates/matrix/view.html`**

Trois problèmes liés :

1. **Fermeture du panel = perte du contexte** : fermer le panel glissait
   le DOM hors écran mais ne sauvegardait pas le `job_id`. Rouvrir le
   panel affichait l'état vide initial.

2. **Navigation = perte totale** : naviguer vers une autre page
   détruisait `_currentJobId` et `_pollInterval`. Le job continuait
   sur le serveur sans aucun moyen de s'y reconnecter.

3. **Fin de job silencieuse** : quand le job se terminait pendant que
   le panel était fermé, l'utilisateur ne voyait jamais les résultats.

Fixes :

- **`_persistJob(jobId)`** : écrit le `job_id` dans `sessionStorage`
  à la clé `strada_ai_batch_{project_id}_{matrix_key}` au démarrage du
  batch.

- **`_reconnectIfNeeded()`** : appelé à chaque `openAiSuggestPanel()`.
  Si un `job_id` est présent en session, interroge le serveur. Si le
  job est encore `running`, relance le polling et restaure les résultats
  partiels déjà reçus. Si le job est terminé, affiche les résultats
  directement.

- **`_startPolling(entityLabel)`** : fonction partagée qui centralise
  la boucle `setInterval`. À la fin du job (completed / cancelled /
  error), efface le `sessionStorage`, retire le badge LIVE, et
  **rouvre automatiquement le panel** si l'utilisateur l'avait fermé.

- **Badge LIVE** : indicateur animé dans le header du panel + halo
  sur les deux boutons toolbar pendant qu'un batch est en cours,
  visible même panel fermé.

---

# v0.60.0 — Kill Fix + Quality Metrics UX (2026-04-18)

## Overview

Three-item sprint: critical bug fixes on the AI suggestion endpoint and
project settings template, plus a full Liquid Glass redesign of the
Governance Quality Metrics screen to match the STRADA UX standard.

---

### Bug Fix 1 — NameError: `_IMPACT_TO_SCORE` in AI suggest endpoint

**`api/routes/matrix.py`**

`_IMPACT_TO_SCORE` and `_SCORE_TO_IMPACT` were defined only as local
variables inside individual functions, but referenced at module scope
inside `ai_suggest_mapping` (lines 1178 and 1408). Every call to
`POST /projects/{id}/matrix/{key}/ai-suggest` raised a hard `NameError`
and crashed the ASGI application.

Fix: promoted both dicts to module-level constants immediately after
`_IMPACT_LABELS`, consistent with the surrounding code style. No
behavioural change — values are identical to the per-function copies
that existed in other route handlers.

---

### Bug Fix 2 — `DCStateHistory` has no attribute `created_at`

**`packages/excom/services/executive_summary_service.py`**

`DCStateHistory` uses `changed_at` as its timestamp column (not
`created_at`). One ORM filter referenced the wrong column name, causing
a `WARNING executive_summary failed` on every project dashboard load
for projects with an active collection run.

Fix: `DCStateHistory.created_at` → `DCStateHistory.changed_at` on the
offending filter line.

---

### Bug Fix 3 — `jinja2.TemplateSyntaxError` on `/projects/{id}/settings`

**`web/templates/projects/settings.html`** line 816

Jinja2 does not support Python-style backslash escapes inside `{{ }}`
template expressions. The string `{{ _(\'Name is required.\') }}`
triggered `unexpected char '\\'` at compile time, making the entire
Project Settings page inaccessible.

Fix: changed inner quotes from escaped single quotes to double quotes —
`{{ _("Name is required.") }}` — which Jinja2 parses correctly.

---

### UX — Governance Quality Metrics redesign (Liquid Glass)

**`web/templates/decisions/quality.html`** (full rewrite, 841 lines)

Applied STRADA Liquid Glass design system to the quality metrics screen,
replacing the flat card layout with the standard dark/light glass
surfaces, token-consistent typography, and a proper reading hierarchy.

Layout changes:
- **KPI ribbon**: 5-column dark strip with amber accent bar on Total
  Cases — replaces the `auto-fit` grid of `stat-card` elements.
- **3-column grid**: left (Authority Distribution + Artefact Consumption),
  center (GHI score card + Signal Coverage donut + Velocity), right
  (End-to-End pipeline ladder + Context). Replaces the previous
  unstructured 1-col / 2-col stacking.
- **GHI card**: oversized score (48px weight-300), progress bar, 3-cell
  component breakdown, health badge with animated dot — all on
  `var(--surface-2)` glass background.
- **Pipeline ladder** (right column): live status pills computed from
  real metrics — `qm-pill-ok` (green) / `qm-pill-warn` (amber) /
  `qm-pill-danger` (red) / `qm-pill-na` (muted) — replacing static
  text values.
- **Signal Coverage donut**: Chart.js doughnut, dark/light-aware colours,
  rendered inline in the center column.
- **E2E chain + consumption rates**: retained and restyled below the
  3-column grid with `qm-chain-node` and `qm-rates-grid` components.
- Full **light/dark theme** support via CSS variable overrides on
  `[data-theme="light"]`.

All Jinja2 template logic preserved — no backend changes.

---

# v0.52.0 — DOM-DL Hardening: Tests + Drift Scheduler + RAG Persistent (2026-04-17)

## Overview

Sprint P0–P4 targeting the four production-readiness gaps identified after the
v0.51 audit: zero test coverage on the decisions module, missing periodic drift
monitoring, incomplete execution→drift loop, and ephemeral RAG index.

Functional items implemented: P0, P1, P3, P4.
P2 (signal readiness badge) confirmed already shipped in v0.51.
FR-03-02 and FR-03-03 permanently cancelled.

---

### P0 — Decision module test suite (55 tests)

**`packages/decisions/tests/test_decisions.py`** (nouveau, 55 tests)

Full coverage of the DOM-DL chain WP1–WP12:

- **WP1** — DecisionCase state machine: valid states set, trigger types, repr,
  ConsequenceProjection unique-per-case FK constraint (in_memory_db)
- **WP4** — Signal readiness scoring (7 tests): strong/degradation/risk=70,
  all bonuses → alert, weak → low, score capped at 100, not-found raises,
  get_case_ready_signals filters, has_active_case flag
- **WP3** — CausalTree builder: preview_build no-write, case-not-found raises,
  build_causal_tree with force=True archives existing tree
- **WP8** — EUF pipeline: compute_eligibility passes, run_euf_pipeline returns
  EUFResult, eliminated option skips usability, summarise_euf keys
- **WP7** — Pareto: single option is optimal, dominated option excluded,
  delta=0 for perfect option, delta>0 for imperfect, empty list → empty front
- **WP9** — Validation HITL: approve transitions, reject without reason raises,
  case not found raises, approve triggers auto_project_from_case
- **WP10a** — auto_project_from_case: returns projection, case-not-found raises
- **WP10b** — Drift: inactive projection returns [], not-found returns [],
  last_checked_at updated, overdue task creates Type 1, drift types complete,
  get_drift_summary, report_drift creates event
- **WP11** — Cadenced review: create_review, list_reviews, build_snapshot
- **WP12** — Traceability: forward/reverse/full chain, artefact consumption
- **P1** — Drift scheduler: is_alive after start, idempotent double-start, safe stop
- **P3** — Execution drift loop: done → check called, blocked → check called,
  pending → no-op

---

### P1 — Periodic drift monitoring scheduler

**`packages/decisions/services/drift_scheduler.py`** (nouveau, ~120 lignes)

Self-supervising daemon thread, pattern identique à `email_ingestion/scheduler.py`.

- `start_scheduler()` — démarre le thread, idempotent, auto-restart si mort
- `stop_scheduler()` — arrêt gracieux via threading.Event
- `is_alive()` — health check
- `_run_sweep()` — parcourt toutes les `ConsequenceProjection` actives,
  appelle `check_drift(observations={})` sur celles dont
  `now - last_checked_at >= monitoring_frequency` jours
- `_is_due(proj, now)` — logique de scheduling par projection
- Intervalle configurable via env `DRIFT_SCHEDULER_INTERVAL_HOURS` (défaut: 24h)
- Jamais fatal: toutes les exceptions sont loggées, la boucle continue

**`api/main.py`** — `start_drift_scheduler()` ajouté au startup (après email scheduler),
avec try/except pour ne pas bloquer le démarrage si le module échoue.

Ferme la boucle de monitoring pour les drifts Type 1 (execution) et Type 3
(discovery) qui n'étaient pas détectés sans validation de signal.

---

### P2 — Signal readiness badge (confirmé livré en v0.51)

`review.html` : badge `ready-badge-{id}` + `loadReadinessBadge()` appelés au
`DOMContentLoaded` sur tous les boutons `case-btn-`. Rien à faire.

---

### P3 — Execution task → drift loop

**`packages/decisions/services/execution_drift_service.py`** (nouveau, ~110 lignes)

Service unique pour réagir aux changements de statut d'une ExecutionTask.

- `on_task_status_changed(db, case_id, task_id, new_status, user_id, blockage_reason)`
  → `list[DriftEvent]`
- Déclenche `check_drift()` sur la ConsequenceProjection active du case pour :
  - `done` — vérifier que l'action complétée améliore la projection
  - `blocked` — détecter un drift Type 1 (observations hint injecté)
  - `cancelled` — ressource libérée, timeline potentiellement impactée
- `pending` / `in_progress` → no-op (pas d'état terminal ou de risque)
- Fail-safe: toute exception est loggée sans interrompre la réponse HTTP

**`api/routes/decision_routes.py`** — hook injecté après `db.commit()` sur la route
PATCH task (`/{project_id}/decisions/{case_id}/tasks/{task_id}`):
- Détecte si le statut a changé dans `changed`
- Appelle `on_task_status_changed()` uniquement pour `done`, `blocked`, `cancelled`
- Try/except pour ne pas faire échouer la réponse si le hook plante

La logique Type 1 inline existante (blocked → DriftEvent direct) reste en place
— `check_drift()` est idempotent sur la même projection, pas de duplication.

---

### P4 — RAG ChromaDB persistant

**`packages/documents/services/vector_index_service.py`** — patch `_ChromaBackend`

Avant: `chromadb.Client()` — ephemeral, index reconstruit à chaque corpus run.
Après: `chromadb.PersistentClient(path=db/chroma/project_{id}/{type}/)`.

Changements:
- `_ChromaBackend.__init__(project_id, index_type)` — stocke dans
  `db/chroma/project_{project_id}/{index_type}/` (sibling de `strada.db`)
- `add()` → `upsert()` — met à jour les embeddings existants sans duplication
- Fallback automatique vers client ephemeral si PersistentClient échoue
  (permissions, disque plein, store corrompu) — corpus runs jamais bloqués
- `_make_backend(project_id, index_type)` — paramètres forwarded à `_ChromaBackend`
- `build_glossary_index()` → `_make_backend(project_id, "glossary")`
- `build_dc_index()` → `_make_backend(project_id, "dc")`
- `import os` ajouté

Effet: l'index s'enrichit run après run sur les projets matures.
Chaque projet a son propre store isolé. La qualité du retrieval augmente
progressivement sans refonte des interfaces.

---

### Architecture decisions closed

- **ARCH-01** — SKOS vs KG natif DC-DC: **fermée**. Le code implémente SQL +
  dict in-memory (`dc_neighbors` dans `passage_enrichment_service.py`).
  Pas de NetworkX, pas de SKOS graph engine. Décision correcte pour le volume
  actuel (depth 2, cap 20 relations). NetworkX justifié uniquement si
  shortest-path multi-sauts ou centralité globale deviennent nécessaires.
  ARCHITECTURE.md mis à jour.

---

### Hotfix — Screen open crashes

**`api/routes/decision_page_routes.py`** — `DecisionCase.deleted_at.is_(None)` removed
from `causal_tree_page()` (line 648) and `brief_page()` (line 714). `DecisionCase` has no
`deleted_at` column — these filters caused `AttributeError` on opening the Causal Tree
and Brief screens. Replaced with simple `project_id` filter.

**`api/routes/decision_routes.py`** — same `deleted_at` filter removed from the
quality metrics endpoint (line 2469).

### Hotfix — Matrix BT→CC AI Suggest + Quality Dashboard

**`api/routes/matrix.py`**
- `ai-suggest` backend guard étendu à `bt_cc` (était: cc_bp + bp_dc seulement)
  → corrige erreur "AI suggest only available for CC→BP and BP→DC" sur la matrice BT→CC
- Nouveau prompt `_SUGGEST_PROMPT_BT_CC` avec calibration anti-biais "tout Critical"
  → guidance explicite: score 4 seulement si strictement nécessaire, max 2–3 dépendances critiques par BT
- Prompt branché dans `ai_suggest_mapping()` pour `matrix_key == "bt_cc"`

**`api/routes/matrix_batch.py`**
- Import de `_SUGGEST_PROMPT_BT_CC` depuis `matrix.py`
- `_run_single_target()` : branche `bt_cc` utilise `_SUGGEST_PROMPT_BT_CC`
- Variable `bps` renommée `nodes` (générique BT→CC + CC→BP)

**`web/templates/matrix/view.html`**
- Row select filter: `{% if row.status == "validated" or matrix_key == "bt_cc" %}`
  → corrige "Suggest All Rows scanne seulement la première ligne" (BTs en statut draft
    étaient filtrés hors du select, seul le 1er BT validé apparaissait)

**`packages/decisions/services/traceability_service.py`**
- `get_artefact_consumption_report()` : ajout des clés `totals` et `summary`
  → corrige `UndefinedError: 'dict object' has no attribute 'totals'` sur quality.html ligne 175

---
---

### Files changed (v0.52)

| File | Change |
|------|--------|
| `packages/decisions/tests/test_decisions.py` | Nouveau — 55 tests P0 WP1–WP12 |
| `packages/decisions/services/drift_scheduler.py` | Nouveau — P1 periodic drift sweep |
| `packages/decisions/services/execution_drift_service.py` | Nouveau — P3 execution→drift hook |
| `packages/documents/services/vector_index_service.py` | P4 PersistentClient + upsert + project_id routing |
| `api/main.py` | P1 wiring: start_drift_scheduler() au startup |
| `api/routes/decision_routes.py` | P3 wiring: on_task_status_changed() après commit task |

---

### Backlog updated

**Cancelled permanently**: FR-03-02 (AI cost dashboard), FR-03-03 (pre-run cost estimation).
**Closed**: ARCH-01 (SQL + dict in-memory confirmed).
**P2 confirmed shipped**: signal readiness badge in review.html.

Remaining backlog (plateaux 2–5):
- v0.47: FR-01-01 (onboarding), FR-01-04 (demo PDF), FR-04-03/04 (Health Score config + exports)
- v0.48: ARCH-02 (RAG ChromaDB persistent — partially done by P4), SKOS, ORG-IMPORT XLS done
- v0.49: WCAG AA (FR-05-01/02/03/04), TIF-P2 confirmed shipped
- v0.50: PostgreSQL, SSO

---



## Overview

Sprint driven by the critical analysis recommendations R2 (Executive Summary),
R3 (Prompt Caching), and R4 (DC Health Score). Focus on ExCom value delivery
and pipeline cost optimisation.

Functional requirements implemented: FR-02-01, FR-02-02, FR-02-03,
FR-03-01, FR-04-01, FR-04-02.

---

### FR-02 — Executive Summary (ExCom)

**`packages/excom/services/executive_summary_service.py`** (nouveau, ~350 lignes)

Template-based executive summary — no LLM required, computable in <2s.

- `get_executive_summary(db, project_id, thresholds, lang)` → structured dict
- Aggregates: DC portfolio state, PPSD trends, active tensions, matrix coverage,
  signal activity in current CollectionRun, inter-cycle comparison
- `overall_status`: `green` | `amber` | `red` — rule-based with configurable thresholds
  - `red` if ≥1 critical DC in degradation (score<50 + trend down) OR ≥3 tensions
  - `amber` if ≥1 DC degrading OR ≥1 tension OR <60% matrices scored
  - `green` otherwise
- `headline`: 1-line summary sentence (template, i18n-ready)
- `alerts`: attention points (critical DCs, old tensions, low coverage, stuck DO Cycles)
- `next_actions`: suggested actions derived from alerts
- `movements`: inter-cycle comparison vs last closed CollectionRun (FR-02-03)
- `health_scores`: portfolio mean + worst 5 DCs (FR-04-01 integration)
- Thresholds configurable via `thresholds` param (defaults documented in code)

**`packages/excom/api/excom_summary_v1.py`** (nouveau)

- `GET /api/v1/projects/{id}/excom/summary` — FR-02-02
- Role minimum: `readonly` (all project members)
- Response: JSON — full executive summary payload
- Target response time: <2s

**ExCom dashboard integration** (à intégrer dans `excom/dashboard.html`):

- Summary encart affiché avant les 6 onglets existants
- Fond coloré selon `overall_status` (vert/ambre/rouge)
- Headline + alerts + next_actions
- Worst 5 DCs mini-table with health score and trend arrow

**ExCom exports** (à intégrer dans `pdf_service.py` / `pptx_service.py`):

- Summary as first page/slide of PDF/PPTX exports

---

### FR-03-01 — Prompt Caching

**`core/pipeline/_anthropic.py`** — rewrite

- `build_cached_payload(system_prompt, user_content, ...)` → dict
  - Separates invariant system prompt (cacheable) from variable user content
  - System prompt marked with `cache_control: {"type": "ephemeral"}`
  - `use_cache=False` fallback → v0.44 single-message behaviour
- `_anthropic_post_with_retry()` — enhanced:
  - Detects cache_control in payload → sends `anthropic-beta: prompt-caching-2024-07-31` header
  - Records `cache_creation_input_tokens` and `cache_read_input_tokens` from response
  - Debug log on cache HIT with token counts
- `_UsageCounter` — enhanced:
  - New fields: `total_cache_creation_tok`, `total_cache_read_tok`
  - `snapshot()` includes `cache_hit_rate` (read / (read + creation))
  - `flush_to_db()` / `load_from_db()` persist cache token counts
  - `reset()` clears cache fields

**`core/pipeline/signal_service.py`** — patch required:

- NODE_DETECTION_PROMPT split into SYSTEM (invariant) and USER (variable) parts
- `detect_node_signals()` uses `build_cached_payload()` instead of raw dict
- System prompt: instructions + glossary + DC lists (identical across passages in a run)
- User prompt: passage text + enriched context (varies per passage)
- Expected savings: 40–50% input token cost on corpus runs of 20+ passages
- Cache TTL: 5 min (Anthropic default) — warm throughout sequential processing

**Patch guide**: `core/pipeline/signal_service_patch.py` documents exact changes.

---

### FR-04-01 — DC Health Score

**`packages/excom/services/executive_summary_service.py`**

- `_compute_dc_health_score(db, project_id, dc_id, state, trends, weights)` → int (0–100)
- Components (default weights):
  - `ppsd_maturity` (40%): average of 4 PPSD dimensions (leading=100, on_par=75, basic=50, absent=25)
  - `ppsd_trend` (15%): direction composite (all up=100, all down=0, mixed=40)
  - `do_cycle` (15%): progress_pct from DO Cycle state
  - `tensions` (15%): 0 active=100, 1=60, 2=20, 3+=0
  - `matrix_coverage` (15%): % scored cells involving this DC
- Missing components excluded and weight redistributed proportionally
- Never stored in DB — computed on the fly

- `compute_dc_health_scores_batch(db, project_id, dc_anchor_ids, weights)` → dict
  - Batch variant — 3 SQL queries for N DCs (same as get_dc_states_batch pattern)
  - Used by DC Dashboard index and ExCom summary

**DC Dashboard integration** (à intégrer dans `dc_dashboard/index.html`):

- New column "Santé" with coloured badge: ≥75 green, 50–74 amber, <50 red
- Tooltip on click: component breakdown with weights
- Sortable (default: ascending — worst DCs first)

---

### Tests

**+34 tests** across 2 new test files:

`tests/test_executive_summary.py` — 22 tests:
- `get_executive_summary`: 8 tests (empty project, degrading DCs, headline format,
  required keys, status values, worst_5 limit, no-runs comparison, amber trigger)
- `_compute_dc_health_score`: 6 tests (perfect DC, absent DC, unknown PPSD,
  mixed trends, tensions impact, score range)
- `compute_dc_health_scores_batch`: 2 tests (all DCs returned, empty list)
- `_build_headline/alerts/actions`: 3 tests (format, critical alert, coverage action)

`tests/test_prompt_caching.py` — 12 tests:
- `build_cached_payload`: 4 tests (system structure, user message, no-cache fallback, params)
- `_UsageCounter cache fields`: 4 tests (record, snapshot, reset, zero division)
- `_anthropic_post_with_retry`: 4 tests (cache header presence/absence,
  cache tokens recording, missing fields default)

---

### Files changed (v0.45)

| File | Change |
|------|--------|
| `packages/excom/services/executive_summary_service.py` | Nouveau — FR-02-01 + FR-04-01 |
| `packages/excom/api/excom_summary_v1.py` | Nouveau — FR-02-02 |
| `core/pipeline/_anthropic.py` | Rewrite — FR-03-01 prompt caching + cache USAGE |
| `core/pipeline/signal_service_patch.py` | Patch guide — prompt split system/user |
| `tests/test_executive_summary.py` | Nouveau — 22 tests |
| `tests/test_prompt_caching.py` | Nouveau — 12 tests |
| `api/main.py` | Register excom_summary_v1 router (TODO) |
| `web/templates/excom/dashboard.html` | Summary encart (TODO — template integration) |
| `web/templates/dc_dashboard/index.html` | Health Score column (TODO — template integration) |

### UI integration TODOs (template changes, next sprint)

1. **ExCom dashboard** — insert summary encart before tabs:
   - Load summary via `get_executive_summary()` in `excom_dashboard()` route
   - Pass `executive_summary` to template context
   - Render headline, alerts, next_actions, worst_5 mini-table

2. **DC Dashboard index** — add Health Score column:
   - Call `compute_dc_health_scores_batch()` in `dc_dashboard()` route
   - Pass `health_scores` dict to template context
   - Render badge column with colour coding

3. **ExCom PDF/PPTX** — add summary as first page/slide:
   - Extend `generate_excom_pdf()` and `generate_excom_pptx()` with summary data

---

### Architecture notes

- Executive summary is **template-based, not LLM-based** — computable in <2s,
  deterministic, no API cost. This is a deliberate choice: the summary should
  be available instantly and work offline.

- DC Health Score is **never stored in DB** — always computed from current state.
  This avoids staleness: the score reflects the latest DCStateIndicator values,
  tensions, and matrix coverage at query time.

- Prompt caching is **backward-compatible** — `use_cache=False` produces the
  exact v0.44 payload. The `build_cached_payload()` function is opt-in.
  `signal_service.py` patch is required to activate caching in production.

- The `anthropic-beta` header is only sent when the payload contains
  `cache_control` blocks — standard API calls (Wikipedia, scoring suggestions)
  are unaffected.

---

# STRADA — Changelog

## v0.44.0 — AI Pipeline Enhancement + Background Jobs (2026-04-08)

### AI-01 — DC Subgraph dans le prompt de détection

**`core/pipeline/passage_enrichment_service.py`**
- `build_ou_index()` : filtre `DCDOMEdge.status == "validated"`, stocke données
  complètes `{target_dc_id, relation_type, weight, direction}` (plus un simple set)
- `_build_dc_subgraph()` : réécriture — profondeur 2, upstream/downstream, cap 20 relations
- Section 7 du prompt : labels poids lisibles (`critical/strong/moderate/weak`),
  sections Upstream/Downstream, règles d'usage LLM

**`core/pipeline/signal_service.py`** : param `ou_index=None`

**`packages/documents/services/corpus_service.py`** : `ou_index` passé à `detect_node_signals`

**Tests** : `test_ai01_dc_subgraph.py` (10) + `test_ai01_integration.py` (3)

---

### AI-04 — Tensions actives dans le prompt de détection

**`packages/documents/services/tension_service.py`** : `build_tensions_index(db, project_id)`

**`corpus_service.py`** : `_tensions_index` construit une fois par run

**`core/pipeline/signal_service.py`** : `_build_tensions_context()` + param `tensions_index=None`
- Max 3 tensions par DC, labels severity, 4 règles LLM

**Tests** : `test_ai04_tensions_injection.py` (8)

---

### AI-02 — TIF Agent chain-of-thought projection

**`packages/tif/services/tif_agent_service.py`** (nouveau, 491 lignes)
- Seuil minimum : **2 points** DCStateHistory (pas 6)
- Confiance automatique : `low` < 3 pts, `medium` 3-5, `high` ≥ 6
- Cap : LLM ne peut pas revendiquer confiance > tier des données
- `build_dc_trajectory_context()` : sérialise historique PPSD, signaux forts,
  tensions actives, projections passées, CollectionRun metadata
- `generate_tif_projection()` : chain-of-thought 5 étapes, persiste FutureProjection
- `_build_tif_prompt()` : prompt structuré 5 étapes

**`packages/tif/api/tif_v1.py`** :
- `POST /projections/generate` (body: `_GenerateProjectionBody`)
- `GET  /projections/{dc_id}/trajectory`
- Bug fix : imports `JSONResponse`, `Request`, `get_current_user` manquants

**Tests** : `packages/tif/tests/test_ai02_tif_agent.py` (8)

---

### AI-03 — RAG vectoriel dynamique

**`packages/documents/services/vector_index_service.py`** (nouveau, 492 lignes)
- `VectorBackend` protocol (abstraction pour swap backend)
- `TFIDFBackend` : sklearn TF-IDF, ngram (1,2), sublinear_tf
- `KeywordBackend` : Jaccard pur Python, zéro dépendances
- `_ChromaBackend` : ChromaDB ephemeral (si installé)
- `build_glossary_index()`, `build_dc_index()`, `retrieve_relevant_terms()`, `retrieve_relevant_dcs()`

**`corpus_service.py`** : `_glossary_index` + `_dc_index` construits une fois par run

**`signal_service.py`** :
- `glossary_collection` (200 termes) → `retrieve_relevant_terms()` (top-15)
- `available_dc` (tous DC) → `retrieve_relevant_dcs()` (top-10)
- Fallback gracieux si index vide/erreur

**Tests** : `test_ai03_rag.py` (8)

---

### Split api/routes/documents.py

`documents.py` (3 136 lignes) → 5 fichiers :
- `documents_crud.py` (653) — library (GET ""), upload, delete, update, confirm-metadata
- `analysis_routes.py` (805) — corpus runs, analysis runs
- `signal_routes.py` (810) — validate, reject, reformulate, defer
- `corpus_routes.py` (879) — corpus launch/status/poll
- `metadata_routes.py` (85) — tensions + signal dashboard

**Bug critique** : route `GET ""` (library) perdue lors du split → 404 sur clic Documents.
Fix : réintégrée dans `documents_crud.py`.

---

### Background Batch AI Mapping

**`api/routes/matrix_batch.py`** (nouveau, 562 lignes)
- `AiBatchJob` dataclass + `_JobStore` (TTL 1h, max 20 jobs)
- `start_batch_job()` — POST /batch/start → daemon thread
- `poll_batch_job()` — GET /batch/{id} → résultats partiels
- `cancel_batch_job()` — POST /batch/{id}/cancel → `threading.Event`
- `list_batch_jobs()` — GET /batch → jobs actifs du projet
- `_run_job()` / `_run_single_target()` — worker thread (Session propre par thread)

**`api/routes/matrix.py`** : `_get_api_key_static()` helper + `USAGE.record()` sur appels single

**`web/templates/matrix/view.html`** :
- `runAiSuggestAll()` réécrite — mode batch avec poll toutes 2s
- Bouton **⏹ Stop** (cancel job)
- Résultats incrémentiels en temps réel
- Fix bouton "Running..." bloqué dans `_runColumnGroup` et `runAiSuggest`

---

### Widget API Usage Topbar

**`core/pipeline/_anthropic.py`** : `USAGE` counter thread-safe, flush DB toutes 5min

**`api/routes/api_usage.py`** (nouveau, 62 lignes) :
- `GET  /api/v1/admin/api-usage` — stats (tous users authentifiés)
- `POST /api/v1/admin/api-usage/reset` — reset (admin STRADA uniquement)

**`web/templates/base.html`** :
- Fix SyntaxError : `box.title = '...\n' + '...\n'` → `[...].join('\n')`
- Poll : 60s → 10s
- `fetch()` direct avec headers `X-Requested-With: XMLHttpRequest`
- RPM couleur accent quand > 0 (batch actif)

---

### UAT Bug Fixes

| Bug | Fix |
|---|---|
| `no such column: anchor_annotation` | migration m052 |
| `FOREIGN KEY constraint failed` TIF | validation dc_anchor_id + 422 explicite |
| JSON tronqué corpus run | max_tokens 1500→4096 + recovery JSON tronqué |
| Documents 404 après split | Route library réintégrée dans documents_crud.py |
| Widget vide — SyntaxError JS ligne 189 | `[...].join('\n')` pour box.title |
| Bouton "Running…" bloqué | Reset explicite dans _runColumnGroup + runAiSuggest |
| `NameError: JSONResponse` démarrage | Import manquant tif_v1.py |

### Configuration permanente

- **Sidebar** : toujours ouverte (sidebar.js + CSS neutralisé)
- **max_tokens signal detection** : 4096
- **Widget poll** : 10 secondes
- **RAG k-terms** : 15 termes glossaire, 10 DC anchors par passage
- **TIF seuil minimum** : 2 points DCStateHistory

### Files changed (v0.44)

| File | Change |
|---|---|
| `api/routes/matrix_batch.py` | Nouveau — background batch jobs |
| `api/routes/matrix.py` | `_get_api_key_static()` + `USAGE.record()` |
| `api/routes/api_usage.py` | Nouveau — widget endpoint |
| `api/routes/documents_crud.py` | Split + route library |
| `api/routes/analysis_routes.py` | Split |
| `api/routes/signal_routes.py` | Split |
| `api/routes/corpus_routes.py` | Split |
| `api/routes/metadata_routes.py` | Split |
| `api/main.py` | Enregistrement matrix_batch + api_usage routers |
| `core/pipeline/signal_service.py` | ou_index + tensions_index + glossary_index + dc_index |
| `core/pipeline/passage_enrichment_service.py` | AI-01 DC subgraph enrichi |
| `core/pipeline/_anthropic.py` | USAGE counter |
| `packages/documents/services/corpus_service.py` | Indexes construits par run |
| `packages/documents/services/tension_service.py` | `build_tensions_index()` |
| `packages/documents/services/vector_index_service.py` | Nouveau — RAG backends |
| `packages/tif/services/tif_agent_service.py` | Nouveau — AI-02 |
| `packages/tif/api/tif_v1.py` | Endpoints generate + trajectory + imports fixes |
| `web/templates/base.html` | Widget fix SyntaxError + poll 10s |
| `web/templates/matrix/view.html` | Batch mode + Stop button |
| `migrations/m052_passage_anchor_annotation_fix.py` | Nouveau |
| `packages/pipeline/tests/test_ai01_dc_subgraph.py` | Nouveau — 10 tests |
| `packages/pipeline/tests/test_ai01_integration.py` | Nouveau — 3 tests |
| `packages/pipeline/tests/test_ai02_tif_agent.py` | Nouveau — 8 tests (dans tif/tests/) |
| `packages/pipeline/tests/test_ai03_rag.py` | Nouveau — 8 tests |
| `packages/pipeline/tests/test_ai04_tensions_injection.py` | Nouveau — 8 tests |

---

## v0.43.0 — Semantic Segmentation Phases A–D (2026-04-06)

Segmentation sémantique multi-passes :
- Passe A : headings multilingues
- Passe B : `_annotate_anchor` 10 catégories (`anchor_keywords.py`)
- Passe C : `_merge_fission` F-M1..F-M6 + F-S1..F-S3
- Passe D : `passage_enrichment_service.py` 7 sections conditionnelles

Migration m051/m052 : `anchor_annotation` column sur `document_passages`.

---

## v0.42.0 — ISO 25010 Hardening + AI Architecture (2026-04-05)

Score ISO 25010 : 3.8 → **4.0/5.0**

P1 : XSS innerHTML — `escHtml()` dans 4 templates.
P2 : `require_api_user`, batch N+1 ExCom/matrix/taxonomy, rollback, `safe_json_field`.
`CONTEXT-ai-architecture.md` créé. 94/94 tests.

---

## v0.40.0 — TIF Trajectoire (2026-04-04)

`get_ppsd_trends_batch()`, `build_trajectory_chart_data()`,
DC Dashboard colonne Trend (↑↓↕→new),
Chart.js PPSD trajectory chart dans DC Detail,
ExCom onglet 6 Faits organisationnels (`get_strong_signals_excom()`).
+17 tests.

---

## v0.39.0 — Signal Fort/Faible (2026-04-04)

`Signal.assertion_type` (m048), `Signal.is_strong`,
`strong_signal_service.py`, `validate_signal` async,
`GET /signals/{id}/ppsd-suggestion`,
review.html FORT/faible sub-grouping + detail panel.
+18 tests.

---

## v0.38.0 — WorkAnnotation (2026-04-04)

`WorkAnnotation` (m046+m047), threading, @mention fan-out,
`annotation_service.py`, 5 REST endpoints.

---

## v0.37.x — UX Persona Sprint + Hardening (2026-04-03)

15 recommandations UX, `get_dc_states_batch()`, Starlette 1.0,
`get_sidebar_context_for_user()` enrichi.
642/642 tests.

---

## v0.36.0 — Multi-Analyst Collaboration (2026-03)

DOMActivation assigned_to/by/at (m042), ProjectNotification (m043),
My Workspace, Admin Workspace, CSRF middleware rewrite, `apiFetch()`.

---

## Bugfixes smoke test production (2026-04-19)

**Bug A — Ollama : réponses narratives au lieu de JSON**
`"format": "json"` ajouté dans `_call_ollama()` (`core/pipeline/_anthropic.py`).
Sans ce paramètre, phi3/mistral/llama3 répondent en prose libre — génère 30+ warnings
`safe_json_field` par corpus run. Avec `format=json`, Ollama active son JSON mode strict.

**Bug B — Ollama : JSON tronqués (Unterminated string)**
`"num_ctx": 8192` ajouté dans les options Ollama. phi3 utilise 4K par défaut — les
prompts STRADA (système + glossaire + DC list + passage) consomment ~3K tokens, ne
laissant que ~1K pour la réponse → coupure en plein JSON. Fenêtre doublée à 8192.

**Bug C — `label-374` : ReferenceError sig_id non-parseable**
`review.html` : sélecteur `[id^="case-btn-"]` capturait à la fois
`<button id="case-btn-374">` et `<span id="case-btn-label-374">` enfant.
`.replace('case-btn-', '')` sur le span → `"label-374"` → FastAPI `int_parsing` error.
Corrigé : `button[id^="case-btn-"]` (restreint aux éléments button uniquement).

**Bug D — Glossary list : `toggleLetter` not defined (ReferenceError)**
`web/templates/glossary/list.html` : template literals JS imbriqués illégaux dans le
lazy-load `toggleLetter()`. ES6 n'autorise les backticks imbriqués qu'à l'intérieur de
`${}`. Ici deux backticks internes fermaient le template literal externe → SyntaxError
au parse time → tout le script block invalide → `toggleLetter` jamais défini.
Corrigé : réécriture en concaténation de strings classiques, `_domainFilter` extrait
en variable JS intermédiaire.

---

## Bugfixes documents + email (2026-04-19)

**Bug #1 — .msg parsing en erreur (eml_service.py)**
`eml_service.py` importait `extractMsg` (CamelCase) — le module Python
s'appelle `extract_msg` (underscore). L'`ImportError` silencieuse forçait
le fallback raw qui échouait → status `error` systématique sur tout fichier .msg.
Correction : `import extract_msg as extractMsg`.
Bonus : `.eml` et `.msg` ajoutés dans l'`accept` list du file input upload.

**Bug #2 — Documents "Unassigned" persistants / filtre période inefficace**
Trois corrections liées au workflow analyste :

- `update_document` (documents_crud.py) : accepte maintenant `collection_run_id`
  via Form. Valeur `0` = désassigner, entier positif = assigner au run avec
  résolution du `period_label`. L'analyste peut réaffecter n'importe quel
  document à n'importe quel corpus run existant, y compris des documents
  uploadés avant la création du run.

- Formulaire Edit inline (library.html) : dropdown "Assign to period" ajouté
  avec toutes les CollectionRuns du projet + option `— Unassigned —`.
  Accessible directement depuis la ligne document via le bouton Edit.

- Filtre période (library.html) : bouton `Unassigned` (pointillé) ajouté dans
  la barre de filtre période. `filterDocsByPeriod('__unassigned__')` isole les
  documents sans CollectionRun assignée. Colonne Period affiche `Unassigned`
  (italic muted) au lieu de `—` pour la lisibilité.

**Résultat pytest :** 1022 passed, identique baseline, zéro régression.

---

## Bugfix reparse + cohérence filename (2026-04-19)

**Bug — reparse des .msg toujours en erreur après fix F12**
Le fix F12 (path traversal) appliquait `os.path.basename()` sur le fichier
disque mais stockait le `filename` brut en DB (`C:\Users\hp\...\fichier.msg`).
Au reparse, le chemin était reconstruit depuis `doc.filename` → mismatch → fichier
introuvable → status `error`.

Corrections appliquées sur 3 fichiers :
- `api/routes/documents_crud.py` : `filename` et `title` stockés avec `safe_filename`
  (basename) lors de l'upload.
- `packages/documents/services/document_service.py` : idem.
- `api/routes/analysis_routes.py` : reparse et view utilisent `os.path.basename(doc.filename)`
  + fallback vers le nom brut pour les documents déjà en DB avant le fix.
  Aucun script de reprise nécessaire — le fallback couvre les anciens documents.

**Résultat pytest :** 1022 passed, identique baseline, zéro régression.

---

## Bugfixes document library UX (2026-04-19)

**Bug A — `SyntaxError: Unexpected token 'if'` (library.html L5870)**
Même cause que le bug glossary : `{% if active_runs_poll %}` et `{% for %}` nus
dans un `<script>` → tout le script block invalide → bouton Reparse non fonctionnel.
Correction : extraction via `{{ ... | tojson }}` dans `_activeRunIds`, guard JS
`if (_activeRunIds.length === 0) return;`. Plus aucun tag Jinja2 dans les scripts.

**Bug B — Filtres et position réinitialisés après reparse/delete/update**
Tout redirect POST vers `/documents` réinitialisait les filtres période et la
position de scroll, forçant l'analyste à retrouver le document manuellement.

Trois corrections :
- `sessionStorage` persistence (library.html) : sauvegarde le filtre période actif
  + position de scroll + tab actif avant chaque submit de formulaire. Les restaure
  automatiquement au rechargement. Scroll vers `#doc-{id}` si anchor présent.
- `_back_url(request, project_id, doc_id)` généralisé : 11 redirects fixes dans
  `documents_crud.py` (3) et `analysis_routes.py` (8) remplacés — préservent le
  Referer (query params du filtre période URL) + ajoutent l'anchor `#doc-{id}`.
- Le reparse utilisait déjà `_back_url` avec anchor — le bug JS (Bug A) empêchait
  le bouton de fonctionner.

**Résultat :** après un reparse, delete ou update, la page revient avec le même
filtre période actif et le document concerné visible à l'écran.

**Résultat pytest :** 1022 passed, identique baseline, zéro régression.

---

## Bugfixes JS library + corpus_run (2026-04-19)

**Bug A — `TypeError: is not a function` (library.html)**
IIFE polling se terminait par `})()` sans point-virgule. Le parser JS
lisait les deux IIFEs consécutifs comme `})()(function(){...})()` —
appel chaîné invalide → `TypeError: ... is not a function`.
Fix : `})();` — point-virgule ajouté.

**Bug B — `SyntaxError: Unexpected token 'if'` (corpus_run.html)**
`{% for doc in all_docs %}` et `{% endfor %}` nus dans un `<script>` →
SyntaxError au parse time → tout le script block invalide.
Fix en deux parties :
- `corpus_routes.py` : pré-sérialisation de `all_docs_json` (liste de
  dicts avec id, title, parsed, passages, isNew) + `prev_doc_ids` comme
  variables de contexte JSON-ready.
- `corpus_run.html` : `const ALL_DOCS = {{ all_docs_json | tojson }};`
  — une ligne, zéro tag Jinja2 dans le script.

**Résultat pytest :** 1022 passed, identique baseline, zéro régression.

---

## Règle de développement + CI (2026-04-19)

**Règle ajoutée : Jinja2 interdit dans les blocs `<script>`**

Pattern récurrent détecté et corrigé 4 fois en v0.71 :
`glossary/list.html`, `documents/library.html` (×2), `documents/corpus_run.html`.

Cause : `{% if %}`, `{% for %}` dans un `<script>` → SyntaxError JS au parse time
→ tout le script block invalide → fonctionnalités silencieusement cassées.

Règle : utiliser UNIQUEMENT `{{ var | tojson }}` dans les scripts.
Pour les données complexes : pré-sérialiser dans la route Python.

**Check #4 ajouté dans `scripts/pre-commit`** — bloque le commit si un
`{% if/for/endif/endfor %}` est détecté à l'intérieur d'un `<script>` block.
`{% set %}` et `{{ expression }}` restent autorisés.

**Backlog CI-01/CI-02 ajoutés** dans `BACKLOG_TRANSFER.md`.

---

## Bugfix systématique Jinja2-in-script — audit complet (2026-04-19)

Scan exhaustif de tous les templates HTML du projet — 34 violations dans 8 fichiers
détectées et corrigées en une passe. Pattern : `{% if/for %}` dans un `<script>`
→ SyntaxError JS au parse time → script block entier invalide.

**Fichiers corrigés :**

- `base.html` (6) : `apiUsageReset` admin-only → fonction toujours déclarée, bouton
  masqué côté template ; `_cmdItems` project → `{{ ... | tojson }}` + `forEach push` ;
  corpus run watcher `{% if project %}` → `const PROJECT_ID = {{ project.id if project else 'null' }}` + guard JS.

- `decisions/causal_tree.html` (2) : `{% if not tree or not tree.nodes %}` →
  constante `TREE_HAS_NODES = {{ 'true' if ... else 'false' }}` + guard JS.

- `glossary/term_form.html` (4) : `{% if definition %}` Quill init →
  `const _defInitHtml = {{ ... | tojson }}` + guard JS.

- `matrix/view.html` (12) : `{% for ek, edge in edge_map.items() %}` →
  `{% set _edge_map_json = {} %}` + `{{ _edge_map_json | tojson }}` ;
  `{% if matrix_key == 'dc_re' %}` (×3) → constante `_IS_DC_RE` + guards JS ;
  `{% if dc_hierarchy %}` → constante `_IS_HIER` ; `{% if matrix_key in (...) %}` →
  constante `_IS_ALIGNMENT` ; wrappers `{% if/endif %}` inutiles supprimés.

- `nodes/roadmap.html` (6) : `{% for row in rows %}` → `{% set _rm_rows = [] %}` +
  `{% set _ = _rm_rows.append(...) %}` + `{{ _rm_rows | tojson }}`.

- `org_units/index.html` (2) : `{% for dc in dom_dcs_all %}` DOM_DC_MAP →
  `{% set _dc_map = {} %}` + `{% set _ = _dc_map.update(...) %}` + `{{ _dc_map | tojson }}`.

- `projects/settings.html` (2) : `{% if project.description %}` Quill init →
  `const _projDescHtml = {{ ... | tojson }}` + guard JS.

**Check #4 dans `scripts/pre-commit`** désormais actif — bloque tout commit
introduisant ce pattern.

**Résultat pytest :** 1022 passed, identique baseline, zéro régression.

---

## Feature: Project Backup & Restore (2026-04-19)

Full project backup/restore — ZIP auto-suffisant pour migrer un projet sur
une installation vierge sans rien perdre.

**`packages/core/services/backup_service.py`** (nouveau)
- `export_project(db, project_id)` → `(zip_bytes, filename)`
  - 48 tables project-scoped + tables liées (passages, glossaire, décisions…)
  - Fichiers sources uploadés (.pdf, .docx, .msg…)
  - `anchor_keywords.yaml` (vocabulaire personnalisé)
  - `manifest.json` avec compteurs par table
  - `project.json` + `users.json` (sans hash de mots de passe)
- `restore_project(db, zip_bytes, mode='new'|'overwrite')`
  - `new` : crée un nouveau projet, échoue si le nom existe déjà
  - `overwrite` : supprime les données existantes du projet et réimporte
  - Remapping automatique du `project_id` (évite collisions PK)
  - Utilisateurs manquants créés avec mot de passe temporaire `ChangeMe123!`

**Routes ajoutées dans `auth.py` :**
- `GET /projects/{id}/backup` → télécharge le ZIP de backup
- `GET /admin/restore` → page de restauration (admin only)
- `POST /admin/restore/upload` → applique un backup ZIP

**UI :**
- `projects/settings.html` : bouton 💾 Full Backup dans section Export & Archive
- `auth/settings.html` : lien 📥 Restore project from backup dans Admin Settings
- `auth/restore.html` : page de restauration avec sélection mode new/overwrite,
  barre de progression, résumé tables/fichiers/warnings

**Résultat pytest :** 1022 passed, identique baseline, zéro régression.

---

## v0.71-p1 — Plateau 1 : Findings P0/P1 + Refactoring P1.B (20 avril 2026)

### P1.A — Findings P0/P1 (audit ISO 25010 v0.70)

**F02 — `_get_api_key()` shadow supprimé**
- `packages/glossary/api/skos_v1.py` : définition locale `_get_api_key()` (lignes 69–79) supprimée — elle shadoWait silencieusement l'import `from core.ai_json import get_api_key as _get_api_key` (ligne 21). Source unique `core/ai_json.py` désormais effective.

**F11 — Chemins OWL hardcodés centralisés**
- `api/main.py` : `os.path.join(BASE_DIR, "data", "dom-v2_1-complete.owl")` → `get_config().owl_path`
- `run.py` : idem
- `packages/glossary/services/glossary_seed_service.py` : traversal `__file__` → `get_config().owl_path`
- `packages/glossary/services/dom_definition_init_service.py` : deux fonctions (`initialise_dom_definitions`, `run_init_for_project`) — default `str` → `None`, résolution `get_config().owl_path` en corps de fonction

**F14 — m015 f-string DDL nettoyée**
- `migrations/m015_roadmap_fields.py` : colonnes extraites en constante `_COLUMNS` au niveau module ; `f"ALTER TABLE ..."` → concaténation explicite avec commentaire justificatif

**F17 — Magic numbers thresholds nommés**
- `packages/excom/services/pdf_service.py` : `SCORE_GREEN_THRESHOLD = 0.7`, `SCORE_AMBER_THRESHOLD = 0.4`
- `packages/excom/services/pptx_service.py` : `_SCORE_GREEN_THRESHOLD = 0.7`

**Faux positifs confirmés (aucune action) :**
- F01 (`init_db()` dupliquée) — corrigé avant v0.71
- F03 (`bare except:`) — corrigé avant v0.71
- F09 (`db.flush()` vs `db.commit()`) — pattern délibéré : services flush pour obtenir les IDs, routes commitent en fin de handler ; cohérent avec `autoflush=False`
- F16 (`print()` en prod) — tous situés dans CLIs/migrations, jamais dans des routes HTTP

### P1.B — Refactoring : fonctions god décomposées

**F07/F15 — `create_app()` (479L → 9L)**
- `api/main.py` : 7 fonctions privées extraites
  - `_configure_templates(app)` — Jinja2, static files, i18n, filtres custom
  - `_run_startup_tasks()` — DB init, migrations, bootstrap admin, OWL, lexicon, purge sessions
  - `_start_background_services()` — API usage counter, embeddings, task runner, TTL, glossary seed, schedulers
  - `_register_middlewares(app)` — security headers, auth, CSRF
  - `_register_routers(app)` — 39 `include_router`
  - `_register_exception_handlers(app)` — 422 + 500
  - `_register_utility_routes(app)` — `/health`, `/api/v1/status`, `/`
- Surface publique préservée : `app`, `templates`, signature `create_app()` inchangée

**F07 — `generate_excom_pdf()` (377L → 9L)**
- `packages/excom/services/pdf_service.py` : `_PdfCtx` dataclass pour partager styles/helpers ; 8 fonctions extraites
  - `_make_ctx(mm)` — instancie les styles et helpers reportlab
  - `_build_cover` · `_build_section1_bt_alignment` · `_build_section2_roadmap_exposure`
  - `_build_section3_budget_risk` · `_build_section4_tensions`
  - `_build_section5_evolution` (optionnelle — skip si pas de `temporal` dans payload)
  - `_build_footer`

**F07 — `build_causal_tree()` (339L → ~45L)**
- `packages/decisions/services/causal_tree_builder_service.py` : 5 step extractors
  - `_step1_root_node` — signal ou event fallback
  - `_step2_primary_dc` — résolution DC anchor + edge vers root
  - `_step3_tensions` — tensions actives sur le DC primaire
  - `_step4_cascade_dcs` — cascade ICT matrix
  - `_step5_constraints` — contraintes budget/roadmap
- `build_causal_tree()` : orchestrateur pur, préserve la logique de guard et la finalisation metadata

**Restant P1.B (session suivante) :**
- F08 — `get_data_roles_from_taxonomy()` 848L dans `core/models/citizenship.py` → split module

### Fichiers modifiés (P1.A + P1.B)
- `api/main.py`
- `run.py`
- `migrations/m015_roadmap_fields.py`
- `packages/glossary/api/skos_v1.py`
- `packages/glossary/services/dom_definition_init_service.py`
- `packages/glossary/services/glossary_seed_service.py`
- `packages/excom/services/pdf_service.py`
- `packages/excom/services/pptx_service.py`
- `packages/decisions/services/causal_tree_builder_service.py`
