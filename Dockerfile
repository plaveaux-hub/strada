FROM python:3.12-slim

LABEL maintainer="Pascal Laveaux"
LABEL description="STRADA — Strategic Trajectory and Risk Arbitration for Data Assets"

# System deps: libmagic for file-type detection, libxml2/libxslt for rdflib
RUN apt-get update && apt-get install -y --no-install-recommends \
    libmagic1 \
    libxml2 \
    libxslt1.1 \
    libpq5 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install Python dependencies first (cached layer)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application source
COPY . .

# Create directories expected at runtime
RUN mkdir -p db logs data

# Default environment
ENV STRADA_HOST=0.0.0.0
ENV STRADA_PORT=8000
ENV STRADA_LOG_DIR=/app/logs

# Persistent data: database, vector store and keys (db/), uploaded documents (uploads/), logs
VOLUME ["/app/db", "/app/uploads", "/app/logs"]

EXPOSE 8000

# Liveness probe
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')" || exit 1

# One worker: background ingestion queue and schedulers live in the server process
CMD ["uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
