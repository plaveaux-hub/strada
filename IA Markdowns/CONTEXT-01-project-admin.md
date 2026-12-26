# CONTEXT 01 — Projects, users and administration

> v0.75 · December 2026

## Concepts

- **Project** — the container of everything. Statuses: active, archived.
- **Global role** (`users.role`): `admin`, `analyst`, `semantic_engineer`, `viewer`. A STRADA admin is admin of every
  project. Only admin and analyst may create a project.
- **Project role** (`project_members.role`): `admin`, `analyst`, `semantic_engineer`, `readonly`. This is the role that
  counts inside a project; `get_project_role(db, user, project_id)` returns it, or None (no access).
- **CDO** — not a role: a designation on the project, one or several people, whatever their role. A CDO signs
  decisions, authorises the AI policy and publishes the reviews (`core.auth.is_project_cdo`).
- **Scopes** — a member may be limited to some capabilities (`project_member_scopes`).

## Files

| File | Role |
|---|---|
| `core/auth.py` | Sessions, roles, `project_route_guard`, `notify_project` |
| `core/object_scope.py` | Every object id of a project URL must belong to that project |
| `api/routes/auth.py` | Login, profile, users, settings, audit, back-up, restore, API keys |
| `api/routes/projects_pkg/` | Project pages: `core`, `archive`, `dashboard`, `analytics`, `citizenship`, `workspace` |
| `packages/projects/services/setup_service.py` | Set-up steps and supervision shown to the project admin |
| `packages/projects/services/project_carryover_service.py` | What a new project takes from an existing one |
| `packages/documents/services/project_clone_service.py` | Copy of the corpus, whole or in part |
| `packages/core/services/backup_service.py` | Project back-up and restore, driven by the database schema |

## Behaviour to know

- **Login**: ten failed attempts per address, then a pause (`login_attempts`). Sessions expire after 30 minutes unused
  and 12 hours at most; all end when the server starts, unless `STRADA_KEEP_SESSIONS_ON_RESTART=1`.
- **Back-up / restore** (`/projects/{id}/backup`, `/admin/restore`) takes the whole project, documents and holders
  included. It reads the schema: a new table with a `project_id` is taken without a change; a table that hangs from
  another one follows its foreign key.
- **Export / import ZIP** (`/projects/{id}/export`) is the older, lighter exchange format. It lists its content by
  hand: prefer the back-up.
- **Delete** follows the foreign keys (`core/cascade.py`). Do not write a list of tables by hand.
- **Archive** hides a project; nothing is lost.

## Do not break

- Write access is decided by `get_project_role()`, never by `scope["full"]`.
- A new write route for a semantic engineer or a CDO must be added to the lists of `core/auth.py`; otherwise the guard
  refuses it.
- Sensitive actions call `log_action()`.
