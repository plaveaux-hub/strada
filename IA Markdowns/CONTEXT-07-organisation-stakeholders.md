# CONTEXT 07 — Organisation and stakeholders

> v0.75 · December 2026

## Concepts

- **Organisation unit** (`org_units`) — a tree (`parent_id`) with dates: a unit is closed, not deleted, so history holds.
  Units are linked to capabilities (`org_unit_dc_links`) and to one another (`org_unit_relations`).
- **Stakeholder** (`stakeholders`) — a person: name, job, data role, unit, e-mail, source.
- **RACI** (`citizenship_raci`) — Responsible, Accountable, Consulted, Informed, per person and per capability. The CDO is
  always Accountable.
- **Holder of a capability** — the user who works on it (`dom_activations.assigned_to`), set in the Admin Workspace: they
  receive its signals and alerts. It is not the RACI, which describes the organisation.
- **DC accountability** (`dc_accountability`) — who answers for a capability on the DC dashboard.

## Files

| File | Role |
|---|---|
| `api/routes/org_units.py`, `packages/org_units/services/ou_import_service.py` | Units; import from Excel or CSV |
| `api/routes/projects_pkg/citizenship.py` | Stakeholders and RACI page |
| `packages/stakeholders/services/stakeholder_crud_service.py` | Stakeholders |
| `packages/stakeholders/services/citizenship_discovery_service.py`, `ner_service.py` | People and teams named in the documents |
| `packages/stakeholders/services/excel_import_service.py`, `ldap_service.py` | Imports; the directory needs the optional `ldap3` |
| `packages/documents/services/stakeholder_service.py` | People named by a signal |
| `core/models/citizenship/` | `org_units.py`, `stakeholders.py`, `dc_state.py`, `collaboration.py` |

## Pages

`/projects/{id}/org`, `/projects/{id}/org/import`, `/projects/{id}/citizenship`.

## Do not break

- A discovered person or unit is a proposal: nothing is written before someone accepts it.
- Never log a directory password.
