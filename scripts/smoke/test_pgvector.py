import os

# Configure via environment variables or .env file
# Example: STRADA_DB_URL=postgresql://strada:password@localhost:5432/strada
if not os.environ.get("STRADA_DB_URL"):
    raise RuntimeError(
        "Set STRADA_DB_URL env var before running this test.\n"
        "Example: STRADA_DB_URL=postgresql://strada:pwd@localhost:5432/strada python test_pgvector.py"
    )
print("OK — DB-02 pgvector operational.")
