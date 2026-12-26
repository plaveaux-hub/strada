# STRADA — Index of the documentation

> Version 0.75 · 25 December 2026. Read the file of the area before changing its code. When a document and the code
> disagree, the code is right: correct the document in the same change.
> The public repository holds the architecture, the code map and the `CONTEXT-*` notes. Specifications, reviews and audits stay
> with the author.

| Start here | Content |
|---|---|
| `ARCHITECTURE.md` | The whole on two pages: request path, data, AI, background work, closed decisions |
| `CODE-MAP.md` | Generated: every table, service module and route with its file. `python scripts/code_map.py` |
| `BACKLOG_PHASES.md` | What is open, what is out of scope, technical rules |
| `CHANGELOG.md` | What shipped, version by version |
| `PROJECT-INSTRUCTIONS.md` | Text for the instructions of the claude.ai Project |

## By area

| File | Covers |
|---|---|
| `CONTEXT-01-project-admin.md` | Projects, users, roles, guard, back-up and restore, clone |
| `CONTEXT-02-referentiel-dom.md` | Strategy chain, four matrices, levels, DC-DC relations, partial structure |
| `CONTEXT-03-corpus-signaux.md` | Documents, passages, corpus runs, signals, tensions, ruptures, anchor check, continuous intake |
| `CONTEXT-04-dom-dl-governance.md` | Decision cases, options, evaluation, signature, consequences, drift, reviews |
| `CONTEXT-05-dashboards-analytiques.md` | DC dashboard, SDRI, TIF, ExCom, value of the work |
| `CONTEXT-06-semantique-vocabulaire.md` | Glossary, lexicon, SKOS mappings, taxonomy, proposals to the DOM model |
| `CONTEXT-07-organisation-stakeholders.md` | Organisation units, stakeholders, RACI |
| `CONTEXT-08-import-staging.md` | Excel import, staging of realizations, ticket connectors |
| `CONTEXT-09-collaboration-annotations.md` | Workspaces, annotations, notifications |
| `CONTEXT-10-email-ingestion.md` | Mailbox and webhook |
| `CONTEXT-11-pipeline-ia-task-manager.md` | AI dispatcher, models, task processes |
| `CONTEXT-12-infrastructure.md` | Database, migrations, security, languages, themes, training |
| `packages/<module>/CONTEXT.md` | Module notes: core, documents, email_ingestion, glossary, import_wizard, matrices, projects, settings, taxonomy |

## By subject

| File | Covers |
|---|---|
| `CONTEXT-commitment-levels.md` | The scale Leading / On Par / Basic, current and target level, commitment met or not |
| `CONTEXT-temporality.md` | The times of a signal, collections, document versions, expired promises |
| `CONTEXT-realization-plan.md` | Plan, budget, effects, milestones and follow-up of a realization |
| `CONTEXT-diagnosis.md` | Expert diagnosis, sequencing, risks, trajectory |
| `CONTEXT-whatif.md` | What-If scenarios |
| `CONTEXT-ai-architecture.md` | Principles of the AI pipeline and what became of the April 2026 plan |
| `CONTEXT-ui-kit.md` | Building a page: layout, themes, event handlers, script policy |
| `CONTEXT-ui-design-system.md` | Design principles of March 2026; the values in force are in `style.css` |
| `DC_TABLE_HORIZONTAL_DESIGN.md` | The horizontal table of capabilities |

## Specifications

All delivered; each says at its head what was built and what was not.

| File | Feature |
|---|---|
| `SPEC-arrival-journal-and-replay.md` | Arrival journal, run manifest, resume, replay |
| `SPEC-native-dc-review.md` | Native capabilities in the review and the analyses, anchor check |
| `SPEC-rupture-tensions-and-levers.md` | Ruptures, exposures, budget and roadmap levers |
| `SPEC-reference-relation-proposals.md` | Proposals to the DOM model |
| `SPEC-dc-readiness.md` | Readiness, accepted risk, relation layers |
| `SPEC-partial-structure.md` | Placeholder capabilities and processes |
| `SPEC-expert-diagnosis.md` | Diagnosis X-0 to X-8 |
| `SPEC-what-if.md` | What-If mode |
| `SPEC-semantic-segmentation-v1.1.md` | Passage segmentation (April 2026; replaces `SPEC-semantic-segmentation.md`) |

## Records

Kept as written on their date; they describe STRADA as it was then.

- Reviews: `REVIEW-user-journeys-2026-12-25.md`, `REVIEW-dom-dl-adequacy-2026-12-25.md`,
  `REVIEW-reader-cdo-journey-2026-12-19.md`, `REVIEW-project-admin-journey-2026-12-19.md`,
  `REVIEW-analyst-journey-2026-12-14.md`, `REVIEW-semantic-engineer-journey-2026-12-14.md`
- Audits: `ISO25010_Audit_v067_2026-12-13.md` (latest), then the earlier `ISO25010_Audit_*` and
  `AUDIT_ISO_25010_v066.html`
- `CALIBRATION-sequencing-2026-11-30.md`, `CONVERSATIONS.md` (to April 2026), `BACKLOG_TRANSFER.md` (April 2026)

## Where do I look to…

| Change | Read |
|---|---|
| the scoring of a matrix | 02 |
| what the AI looks for in a document | 03, 11 |
| a step of the decision cycle | 04 |
| the ExCom page or its exports | 05 |
| a glossary relation or a mapping | 06 |
| who may do what | 01 |
| a connector | 08 (tickets), 10 (e-mail) |
| an AI job | 11 |
| a table or a column | 12 |
| a page | `CONTEXT-ui-kit.md` |
