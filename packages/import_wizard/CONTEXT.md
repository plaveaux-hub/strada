# packages/import_wizard — imports and staging

> v0.75. Read `IA Markdowns/CONTEXT-08-import-staging.md`.

| Service | Role |
|---|---|
| `import_service` | Excel / CSV import of a level: inspect, preview, execute, roll back a batch |
| `re_staging_service` | Realizations waiting: stage, qualify with the AI, decide, commit, pull from Jira and ServiceNow |
| `re_dispatch_service` | Rules that give a row to an analyst |

Hierarchy of a file: `flat`, `indent_column`, `parent_ref_name`, `parent_ref_id`, `multi_column` (`models/__init__.py`).
JSON: `api/v1.py`. Pages: `api/routes/import_data.py` (levels) and `api/routes/projects_pkg/analytics.py` (staging).
The reading of files is in `core/importer.py`.
