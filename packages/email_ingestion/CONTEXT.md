# packages/email_ingestion — mailbox and webhook

> v0.75. Read `IA Markdowns/CONTEXT-10-email-ingestion.md`.

One IMAP mailbox for the installation, routing per project. Gmail and Outlook are read through IMAP: their OAuth sign-in is not
implemented, and the `gmail_*` / `outlook_*` columns stay empty.

| File | Role |
|---|---|
| `models/__init__.py` | System configuration, project configuration, permissions, log |
| `services/config_service.py` | `get_system_config`, `upsert_project_config`, `enable_project`, `user_can` |
| `services/ingestion_service.py` | `run_all_enabled_projects`, `run_project`, `process_raw_email` |
| `services/connector/imap_connector.py` | `fetch_unseen`, `test_connection` |
| `services/connector/webhook_connector.py` | `verify_signature`, `reconstruct_raw_email` |
| `services/parser/email_parser.py` | `parse`, `is_allowed` |
| `services/scheduler.py` | One polling thread |
| `api/v1.py`, `api/web.py` | JSON (installation and project), pages |

Messages become documents through `packages.documents`; the triage and the nightly intake do the rest. Passwords and secrets use
the encrypted column type of `core/crypto_store.py`.
