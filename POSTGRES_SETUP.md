# STRADA — PostgreSQL Setup Guide

## Prerequisites

- PostgreSQL 14 or later running; 16 with the pgvector extension recommended (image `pgvector/pgvector:pg16`)
- `psycopg2-binary`, installed with `requirements.txt`

## Step 1 — Create database and user

```sql
CREATE USER strada WITH PASSWORD 'yourpassword';
CREATE DATABASE strada OWNER strada;
GRANT ALL PRIVILEGES ON DATABASE strada TO strada;
```

## Step 2 — Set environment variable

In `.env` (copy from `.env.example`):

```
STRADA_DB_URL=postgresql://strada:yourpassword@localhost:5432/strada
STRADA_DB_SCHEMA=strada
```

Or with Docker:

```
STRADA_DB_URL=postgresql://strada:yourpassword@db:5432/strada
```

## Step 3 — Run migrations

```bash
python migrate.py
```

This will:
1. Create the `strada` schema inside your database
2. Create all tables
3. Apply all migrations in order
4. Report status for each migration

## Step 4 — (Optional) Import existing SQLite data

If migrating from SQLite:

```bash
python scripts/export_sqlite.py --out migration_export.json
python scripts/import_to_pg.py --src migration_export.json
python scripts/verify_migration.py --src migration_export.json   # compares the row counts
```

Or copy directly, table by table: `python scripts/sqlite_to_postgres.py`. Copy the two key files of `db/` as well: without
`.strada_data_key`, the stored credentials cannot be read.

## Step 5 — Start STRADA

```bash
python run.py
# or
start.bat   # Windows
```

## Docker Compose

The `docker-compose.yml` of the package starts PostgreSQL 16 with pgvector, then STRADA:

```bash
export POSTGRES_PASSWORD='a-long-password'
export STRADA_ADMIN_PASSWORD='another-one'
docker compose up -d
```

`STRADA_LLM_BACKEND`, `ANTHROPIC_API_KEY` and `STRADA_OLLAMA_URL` are read from the environment the same way. The key files of
`db/` live in the volume `strada_db`: back it up with `strada_pgdata`.

## Notes

- The schema is created automatically on first connection (`CREATE SCHEMA IF NOT EXISTS strada`)
- All SQL in STRADA is dialect-aware — SQLite and PostgreSQL behave identically
- Connection pooling is pre-configured (pool_size=10, max_overflow=20)
- `pool_pre_ping=True` detects stale connections automatically
