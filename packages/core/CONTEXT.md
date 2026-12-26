# packages/core — shared infrastructure

> v0.75. Everything else depends on this package: keep it small and stable.

| Folder | Content |
|---|---|
| `auth/` | `api_deps.py` (`require_api_user`, `require_project_member`, `require_admin` for the JSON routers), `passwords.py` (Argon2id), `jwt_service.py` (API tokens and keys), `sessions.py`, `user_resolver.py` |
| `database/` | `provider.py`: engine, pool, SQLite pragmas, PostgreSQL schema |
| `config/` | `settings.py` (environment), `languages.py` |
| `audit/` | `log_action()` |
| `services/` | `backup_service.py`: back-up and restore of a project, driven by the database schema |
| `utils/`, `logging/` | Small helpers, log files |

Pages use `core/auth.py` and `core/database.py` (folder `core/` at the root), which rely on this package.

- Roles inside a project come from `core.auth.get_project_role()`.
- `tenant_id` columns date from an early plan and keep the value `default`. **Do not add one**: multi-tenancy is deferred.

See `IA Markdowns/CONTEXT-01-project-admin.md` and `CONTEXT-12-infrastructure.md`.
