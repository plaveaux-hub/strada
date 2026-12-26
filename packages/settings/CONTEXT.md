# packages/settings — settings and profile

> v0.75. Settings are key / value rows of `app_settings`; a change that matters is journalled.

| Service | Role |
|---|---|
| `settings_service` | `get_setting`, `set_setting` |
| `system_service` | Version, name, modules shown in About |
| `profile_service` | Profile, password |
| `embedding_service` | Embedding models: catalogue, download, warm-up |
| `model_pin_service` | The models a project runs on, fixed at its first run |

Families of keys: `llm.*` (backend, model, tuning), `ingestion.*`, `dom_dl.*` (evaluation of options), `flux.*`,
`project.model_pin.*`, `org.*`. JSON: `api/v1.py`. Pages: `api/routes/auth.py` (Settings), `llm_tuning.py`, `rag_index.py`.

Themes are five (dark, light, high-contrast, blue, green).
