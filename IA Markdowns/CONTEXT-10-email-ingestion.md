# CONTEXT 10 — E-mail ingestion

> v0.75 · December 2026

One mailbox for the installation, read by IMAP; each project says which messages it takes. Gmail and Outlook are read
through IMAP too: their OAuth sign-in is **not implemented** (the pages answer "not configured"). The webhook route
exists but **cannot be used from outside yet**: the session and CSRF checks stop the call, and nothing saves its secret. Its tab is hidden in
Settings unless it was already chosen.

## Path of a message

1. The scheduler reads the unseen messages every `poll_schedule_minutes` (15 by default).
2. For every enabled project, `is_allowed()` applies its routing: all, subject prefix, allowed or blocked senders.
3. Attachments of the allowed types (pdf, docx, xlsx, pptx, txt, csv by default) and, if asked, the body become documents of
   the corpus, in the triage queue. A log line is written, whatever the result.
4. They are analysed by the nightly continuous intake or by the next corpus run (see 03).

## Tables

`email_ingestion_system_config` (one row; credentials encrypted), `email_ingestion_project_config` (routing, what to
store), `email_ingestion_permissions` (view the log, run, configure), `email_ingestion_log`.

## Files

| File | Role |
|---|---|
| `packages/email_ingestion/services/ingestion_service.py` | Fetch, route, store, log |
| `packages/email_ingestion/services/connector/imap_connector.py`, `webhook_connector.py` | Sources |
| `packages/email_ingestion/services/parser/email_parser.py` | Reading of a message |
| `packages/email_ingestion/services/config_service.py`, `scheduler.py` | Settings, permissions, polling |
| `packages/email_ingestion/api/web.py`, `v1.py` | Pages and JSON |

Pages: Settings → Email Ingestion (mailbox), Project Settings → Email Ingestion (routing),
`/projects/{id}/email-ingestion` (log).

## Do not break

- Documents need an owner: `_ingestion_user_id()` takes the project's admin; never write user 0.
- A webhook is accepted only with its token. When a secret is set, a missing or wrong signature is
  refused.
- One polling thread for the installation.
