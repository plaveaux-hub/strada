"""
STRADA — launch script.

Usage:
    python run.py

Reads .env (if present) into the environment — values already set in the environment win —, then serves
STRADA on STRADA_HOST:STRADA_PORT (default 127.0.0.1:8000) and opens the browser.
"""

import multiprocessing
import os
import sys
import webbrowser
import threading
import uvicorn

# Required on Windows when using multiprocessing with 'spawn' start method.
# Must be called before any other multiprocessing activity.
multiprocessing.freeze_support()


def load_dotenv(path: str) -> None:
    """KEY=VALUE lines of a .env file into os.environ (no override; '#' starts a comment)."""
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            value = value.split(" #", 1)[0].strip().strip('"').strip("'")
            if key.strip() and value:
                os.environ.setdefault(key.strip(), value)


def open_browser(port: int = 8000):
    """Open browser only once the server is ready (polls /health)."""
    import time
    import urllib.request

    url      = f"http://localhost:{port}"
    health   = url + "/health"
    deadline = 60      # max wait in seconds
    interval = 0.5     # poll every 500 ms
    elapsed  = 0.0

    while elapsed < deadline:
        try:
            resp = urllib.request.urlopen(health, timeout=1)
            if resp.status == 200:
                break          # server is ready
        except Exception:
            pass               # noqa: silent — server not ready yet
        time.sleep(interval)
        elapsed += interval

    webbrowser.open(url)


def main():
    # Ensure we're running from the project directory
    project_dir = os.path.dirname(os.path.abspath(__file__))
    os.chdir(project_dir)

    # Add project dir to path
    if project_dir not in sys.path:
        sys.path.insert(0, project_dir)
    load_dotenv(os.path.join(project_dir, ".env"))
    host = os.environ.get("STRADA_HOST", "127.0.0.1")
    port = int(os.environ.get("STRADA_PORT", "8000"))

    # Check OWL file
    from packages.core.config.settings import get_config as _get_config
    owl_path = _get_config().owl_path
    if not os.path.exists(owl_path):
        print("=" * 60)
        print("  WARNING: DOM taxonomy OWL file not found!")
        print(f"  Expected at: {owl_path}")
        print("  Copy your dom-v2_1-complete.owl to the data/ folder.")
        print("=" * 60)
        print()

    print("=" * 60)
    from packages.core import __version__
    print(f"  STRADA v{__version__}")
    print(f"  Starting server at http://{'localhost' if host in ('127.0.0.1', '0.0.0.0') else host}:{port}")
    print("  Press Ctrl+C to stop")
    print("=" * 60)

    # Open browser automatically — waits for /health before opening
    threading.Thread(target=open_browser, args=(port,), daemon=True).start()

    # Start server
    uvicorn.run(
        "api.main:app",
        host=host,
        port=port,
        reload=False,
        log_level="info",
    )


if __name__ == "__main__":
    main()
