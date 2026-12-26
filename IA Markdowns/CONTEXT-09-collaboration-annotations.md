# CONTEXT 09 — Workspaces, annotations, notifications

> v0.75 · December 2026

## Workspaces

- **My work** (`/projects/{id}/my-workspace`) — what waits for the user across the runs: signals, tensions, ruptures,
  decisions; filters *Mine* and *To assign*; keyboard triage.
- **Admin Workspace** (`/projects/{id}/admin-workspace`) — set-up steps, holders of the capabilities, backlog per holder
  with the age of the oldest signal.
- **My Realizations** — the realizations a user carries.
- A CDO finds what waits for a signature through `cdo_queue_service`.

## Annotations

`work_annotations`: a note, a question or a message on any object (signal, tension, capability, node, document, decision,
TIF, ExCom, SDRI…), in threads, with `@mention`. The panel lives in one file,
`web/templates/ui-kit/_annotation_drawer.html`. A page sets `ann_project_id`, `ann_object_type`, `ann_object_id`,
`ann_current_user_id` and `ann_current_username`, includes the file and calls `openAnnotationDrawer(type, id, title)`.

**Opened to the AI** (`llm_eligible`, off by default): the annotation joins the prompts that concern its object. Role:
`context`, `rationale`, `constraint` or `validation` (a message: context or validation only). Weight = age decay × type
(note 1.0, question 0.7, message 0.3) × status (0.5 once resolved); a passage marked critical counts double, an excluded one
not at all. Below 0.05 it is left out. `annotation_service.compute_llm_weight()`,
`core/pipeline/annotation_prompt_injector.py`; weights recomputed every 24 hours.

## Notifications

`project_notifications`; `core.auth.notify_project()` writes them, `packages/notifications/services/link_service.py` gives
the page each one speaks of. E-mail digests need an SMTP server (Settings → Notifications). Webhooks per project. Decision
signatures are never sent by e-mail.

## Do not break

- An annotation that cannot be injected never stops an AI call.
- The panel moves itself under `<body>` when it opens: keep that, or it stays hidden behind the page.
