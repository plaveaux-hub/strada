# packages/projects — projects

> v0.75. Read `IA Markdowns/CONTEXT-01-project-admin.md`.

| Service | Role |
|---|---|
| `project_service` | Create, update, list, figures of the dashboard (coverage of each matrix, 100 % at most) |
| `clone_service` | Copy of the structure: activations, domains, nodes, links |
| `project_carryover_service` | What a new project takes from another: settings, types, glossary, organisation, members, annotations… |
| `setup_service` | Set-up steps and supervision of the project admin |
| `scope_service` | Capabilities a member may work on, updates waiting for approval |

The corpus is copied by `packages/documents/services/project_clone_service.py`; back-up and restore are in
`packages/core/services/backup_service.py`. JSON: `api/v1.py`, `api/scopes_v1.py`. Pages: `api/routes/projects_pkg/`.

The dashboard of a project is `/projects/{id}`, without a suffix.
