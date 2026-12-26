# CONTEXT 12 — Infrastructure

> v0.75 · December 2026

## Database and migrations

SQLite in WAL mode, or PostgreSQL (`STRADA_DB_URL`, see `POSTGRES_SETUP.md`). `migrations/runner.py` applies the missing
migrations at start and notes them in its history table.

```python
from migrations._dialect import add_column

def run(engine) -> dict:
    with engine.begin() as conn:
        done = add_column(conn, "projects", "my_column", "VARCHAR(50)")   # False when it already exists
    return {"migration": "m131_my_change", "done": done}

upgrade = run
```

Next number: m131. Rules: safe to run twice, on both databases; never change a migration that shipped; add the column to the
model too. SQLite has no `ADD COLUMN IF NOT EXISTS`. A `text()` query with `IN` needs one placeholder per value.

## Security

- Passwords: Argon2id (`packages/core/auth/passwords.py`). Sessions in the database, cookie `HttpOnly`,
  `SameSite=Strict`, `Secure` unless `STRADA_INSECURE_COOKIES=1`.
- CSRF: double-submit cookie, checked by a middleware of `api/main.py`; a route has nothing to call.
- Headers: script policy with a nonce (`core/csp.py`), HSTS, no-sniff, frame, referrer, permissions.
- API keys and tokens for the JSON API: `packages/core/auth/jwt_service.py`.
- Credentials at rest: `core/crypto_store.py`, key in `db/.strada_data_key`. **Back the key up with the database.**
- Uploads are read with a limit (`core/uploads.py`); addresses called by the server are checked (`core/net_safety.py`);
  rich text is cleaned (`core/html_sanitize.py`).

## Languages

Source language: English. Seven catalogues in `locales/<lang>/LC_MESSAGES/messages.po`; STRADA compiles a
catalogue when it is missing or older than its `.po` (the compiled files are not all in git). In a template `{{ _("Text") }}`; in a script, pass the text with `tojson`. Order of choice:
the user's language, then the browser's. After a change, restart.

## Look

One stylesheet, `web/static/css/style.css`, with tokens for five themes (dark, light, high-contrast, blue, green). Never write
a colour in a page. See `CONTEXT-ui-kit.md`.

## Training

`/training` and five guides, open to any signed-in user; `python seeds/training_seed.py [--reset]` creates the project and its five users.

## Tests

`python -m pytest -p no:cacheprovider` (15 to 30 minutes; `-m "not slow"` is shorter). The suite uses an in-memory database and
the mock backend. Never import `api.main` by hand against a real installation: importing it starts the application.
