# STRADA — Backlog

Open items only (purged 13 December 2026). Delivered items are not listed here: see `CHANGELOG.md` for what
shipped, and the audits (`ISO25010_Audit_v067_2026-12-13.md`) for quality findings. The previous version of this
file, with the full history of closed items, is kept locally in `_attic/BACKLOG_PHASES_until_2026-12-13.md`.

**Version numbering.** The CHANGELOG already holds v0.68 to v0.72 (April 2026), before the line restarted at
v0.6x. To avoid two releases with the same number, the release after v0.67.0 is **v0.75**.

---

## 1. v0.67.0 — follow-up

| ID | Item | Owner | Note |
|---|---|---|---|
| R67-2 | Review of run #21 (New UAT) | Pascal | Compared with #16 on 13 December: 2 DC proposals outside the taxonomy (9 before), 3 duplicates merged, provenance ollama / qwen3-strada. Three anchors to correct at review: signals 764, 775, 779 (see V75-4) |

## 2. v0.75 — planned

| ID | Item | Spec | Note |
|---|---|---|---|
| V75-1 | Arrival journal and run replay | `SPEC-arrival-journal-and-replay.md` | Steps 1 to 5 delivered (13–24 Dec; a re-run uses the engine of the run it repeats, single-pass runs are replayable on today's context). Resume continues the run itself: confirmed 24 Dec. Open: nothing |
| V75-7b | Remaining analyses read the natives | `SPEC-native-dc-review.md` §6 | Delivered 19 Dec (executive summary portfolio, TIF projections and timeline, need and effect proposals, RE follow-up and capability roadmap). DC Dashboard index: one health score per native (24 Dec). Open: nothing |
| V75-4 | Anchor check — follow-up | `SPEC-native-dc-review.md` §7 | Delivered 14 Dec (anchor check at the end of each run, flags in the review and in My vocabulary work, candidates of new-DC proposals; CHANGELOG v0.75). Open: watch the judge on the next runs (benchmarked on six signals); decide whether the extraction prompt's DC index should embed the S1–S15 sections too (changes extraction) |
| V75-8 | Proposals to change the DOM reference relations | `SPEC-reference-relation-proposals.md` | Delivered 19 Dec (proposals, field evidence, CSV export, pool pack, author's decision, closing at the OWL load). Exchange between engineers, CDO validation and e-mails delivered 24 Dec (SPEC §5c). Open: step 3, sharing between installations by a register published with each OWL release — when a second installation exists |
| V75-9 | Continuous intake — follow-up | CHANGELOG v0.75 | Delivered 15–18 Dec: IMAP e-mails and tickets queued as documents, nightly flux run (opt-in), routing by DC holder, backlog per holder and age, period runs leave out what the flux read, in-app alerts for strong signals and ruptures. Open: SMTP for the e-mail digest (author's machine), "hypothesis" assertion type for signals under investigation (to judge on the test e-mail) |
| RC | Reader / CDO journey | `REVIEW-reader-cdo-journey-2026-12-19.md` | Delivered 24 Dec. Several CDOs per project: decided 24 Dec. Open: a session with a real CDO |
| PA | Project Admin journey | `REVIEW-project-admin-journey-2026-12-19.md` | Delivered 24 Dec. Open: a session with a real project admin |
| V75-5 | UI text built in JavaScript | — | Delivered 19–24 Dec (template literals included). Open: sentences mixed with values inside template literals, and static .js files |

## 3. Development — not scheduled

| ID | Item | Priority | Note |
|---|---|---|---|
| AUD-06 | Split the functions above complexity 30 | P2 | 68 in the ratchet baseline (`tests/test_complexity_ratchet.py`); split each when its module is next changed |
| RUFF-01 | Remaining ruff warnings | P3 | 51 unused local variables, 41 `raise` without `from`; no effect on behaviour |
| Q-19 | More than one worker process | P3 | One worker serves ~15 req/s. The matrix job store, the thread registry and the LLM usage counter live in process memory. Needed only beyond a few dozen simultaneous users |

## 4. Author work (DOM corpus and OWL)

| ID | Item | Priority | Note |
|---|---|---|---|
| C-04 | Word documents: remove Levels 1 to 5 | P1 | Full DOM passage on Level 1 to Level 5, "maturity score" wording of the Frameworks guide, OWL prose saying "maturity"; the ten v2.1 sheets of Full DOM still to add |
| C-01 | KPI catalogue (274 KPIs) | P2 | The list or tier breakdown of the 15 KPIs beyond the book's 259 is needed |
| C-02 | Framework grid: 12 frameworks × 69 capabilities | P2 | Validate the 72 proposed ratings for the six DOM 2.1 capabilities; then seed the registry and recompute the macro-process percentages |
| C-03 | RUN.L2.3 specification sheets | P2 | Drafts in `data/dom_sections.json`; BUILD.L2.3 sheets to verify |
| C-05 | Validate the three corrected Word documents | P2 | Full DOM, Frameworks guide, Overview; Postulate, Decision Layer and Glossary to proof-read |
| C-09 | Review of the derived DC relations (OWL v2.3.1) | P2 | `owl_v2_3_1_review.csv`: 10 broken precedence loops, 15 deprecated `relatedTo` associations, primary focus of six RUN.L2.3 L3 |
| C-10 | Publish dom-taxonomy v2.3.1 | P2 | Committed locally (`bf99b64`, `9ed2a73`); push pending |
| C-07 | Default prerequisites in the DOM taxonomy | P3 | Minimum level a source DC must hold before a dependent DC can reach its target, with rationale (What-If, start thresholds). Until then only the project layer applies |
| C-08 | Readiness profiles per DC anchor in the DOM taxonomy | P3 | Per anchor and readiness level, the necessary and sufficient minimum on People / Process / System / Data |
| F-03 | On-screen validation by the author | P2 | Continuity page, ExCom panel on Level-3 cases, realization actor picker, DC-DC relations tab |

## 5. UAT and installation

| ID | Item | Note |
|---|---|---|
| T-01 | UAT with the local model (`qwen3-strada`) | In progress (New UAT project). Check: share of undated signals, DC proposals outside the taxonomy, excerpts traceable to their passage, duplicates |
| F-08 | Named-entity recognition model on the author's machine | GLiNER and spaCy are installed in `.venv`; the spaCy model `xx_ent_wiki_sm` is not (`python -m spacy download xx_ent_wiki_sm`); the GLiNER model downloads on first use |

## 6. Open questions

| ID | Question |
|---|---|
| D-01 | DOM-related skills taxonomy |
| D-02 | Sufficiency-threshold calibration mechanism (What-If Q4 is provisional until then) |
| D-03 | Full question set of the AI Policy questionnaire |
| D-04 | Data Capability Model dedicated to AI practice (the 15 AI L3 of DOM v2.2 cover part of it) |
| D-05 | Does the What-If mode also require every native DC to have at least one anchor, or may simulations keep natives without anchor? |

## 7. Ideas — not planned

- New analytical views for the less instrumented L3.
- Guided onboarding wizard for new projects.
- Personal-data export and anonymisation.
- Documented public API (OpenAPI) for third-party integrations.
- DOM OWL deliveries B / C / D (MANAGE, BUILD, RUN): content of sections S1–S15.

## 8. Out of scope

- SSO / OIDC: cancelled for good.
- Multi-tenancy / SaaS (`tenant_id`, row-level isolation, tenant administration): deferred sine die.
- Redis cache and Celery / ARQ workers: not needed for a single-organisation deployment.

---

## Technical rules (all versions)

- Writes are authorised with `get_project_role()`, never `scope["full"]`.
- No Jinja2 control tags inside `<script>`; pass data with `{{ var | tojson }}`.
- Every LLM call goes through `llm_call()` (backend routing; confidential corpora never leave an Ollama setup).
- Visible writes end with `db.commit()`.
- FastAPI: fixed routes before path parameters.
- English only in code, comments, UI and documentation.
- Migrations are idempotent.
- The pre-commit hook (`scripts/pre-commit`, installed in `.git/hooks`) must pass; strict-parsing exemptions are
  listed in its `EXEMPT_JSON` with a reason.
