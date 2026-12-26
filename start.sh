#!/usr/bin/env bash
# start.sh — STRADA development server (Linux / macOS)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

echo
echo "  ========================================"
echo "    STRADA - Starting..."
echo "  ========================================"
echo "  Stack : FastAPI + Jinja2 + SQLite WAL"
echo "  AI    : Anthropic API / Ollama / Mock"
echo

# ── Step 1/3 : Ollama (optional) ───────────────────────────────────────────
echo "[1/3] Checking Ollama..."
if ! command -v ollama &>/dev/null; then
    echo "      Ollama not found — skipping. AI backend will use Anthropic API."
else
    # Check if already running
    if curl -s --max-time 2 http://localhost:11434 &>/dev/null; then
        echo "      Ollama already running on port 11434 — OK."
    else
        echo "      Starting Ollama in background..."
        ollama serve &>/dev/null &
        sleep 2
        if curl -s --max-time 3 http://localhost:11434 &>/dev/null; then
            echo "      Ollama started successfully."
        else
            echo "      [WARN] Ollama may not have started — STRADA will continue anyway."
        fi
    fi
fi

# ── Step 2/3 : Activate virtualenv ─────────────────────────────────────────
echo "[2/3] Activating virtual environment..."
if [ -f ".venv/bin/activate" ]; then
    source .venv/bin/activate
elif [ -f "venv/bin/activate" ]; then
    source venv/bin/activate
else
    echo "[WARN] .venv not found — run setup_env.sh first"
fi

# ── Step 3/3 : Start STRADA ────────────────────────────────────────────────
export STRADA_INSECURE_COOKIES=1
echo "[3/3] Starting STRADA on http://localhost:8000 ..."
echo
python run.py
