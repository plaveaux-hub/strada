# CONTEXT 08 — Imports, staging of realizations, tickets

> v0.75 · December 2026

## Excel import of the chain

`/projects/{id}/import/{level}` for targets, capabilities, processes and realizations: read the file, map the columns,
choose how the hierarchy is written (`flat`, `indent_column`, `parent_ref_name`, `parent_ref_id`, `multi_column`), preview,
execute. Every import is a batch that can be rolled back. `packages/import_wizard/services/import_service.py`,
`core/importer.py`.

## Staging of realizations

A portfolio holds many projects that touch no data capability. They are staged first (`re_staging`), and only the chosen
ones become realizations.

1. **Stage** — Excel / CSV, Jira or ServiceNow.
2. **Qualify** — the AI gives a relevance score, a reason and a sub-type (`ai_status`: pending, processing, done, error).
3. **Dispatch** — the first rule that matches wins, in order of priority: `domain`, `re_type`, `dc_score`, `origin`. No
   rule: the common pool.
4. **Review** — the analyst selects, rejects or defers.
5. **Commit** — the selected rows become realizations; the others stay for the record.

`Project.re_relevance_threshold` (0.5) is the score from which a row is suggested.

| File | Role |
|---|---|
| `packages/import_wizard/services/re_staging_service.py` | Stage, qualify, decide, commit, pull from Jira and ServiceNow |
| `packages/import_wizard/services/re_dispatch_service.py` | Rules |
| `api/routes/projects_pkg/analytics.py` | Pages `/projects/{id}/import/re/dashboard`, `/review`, `/dispatch-rules` |

## Tickets as evidence

`packages/ticket_ingestion` reads Jira, ServiceNow and Azure DevOps on a schedule and turns tickets into documents of the
corpus: they go through the continuous intake like an e-mail (see 03). This is another path than the staging above.

## Do not break

- Connector addresses pass `core/net_safety.py`: no call to the machine itself or to a cloud
  metadata service. Company addresses stay allowed, for tools installed on site.
- Tokens are encrypted at rest and never logged.
