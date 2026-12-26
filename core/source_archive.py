"""
source_archive — the corresponding source of the running STRADA, as a zip (AGPL-3.0 section 13).

STRADA is licensed under the GNU AGPL: everyone who uses it over a network must be offered its source. The page
footer links to /source, which redirects to STRADA_SOURCE_URL when the operator publishes the code elsewhere
(a Git repository), and otherwise sends this archive, built from the files of the running installation.
Data, keys, logs and uploaded documents are never included.
"""
from __future__ import annotations

import fnmatch
import io
import os
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKIP_DIRS = {".venv", "venv", ".git", "db", "logs", "uploads", "exports", "_attic", "__pycache__",
             ".pytest_cache", ".ruff_cache", "dist", "node_modules"}
SKIP_FILES = {".env", ".coverage"}
SKIP_GLOBS = ("*.db", "*.db-wal", "*.db-shm", "*.pyc", "*.log", "*.bak", "*.sqlite", "*.sqlite3", "*.key")

_cache: dict = {}


def build(version: str, root: str = ROOT) -> bytes:
    """Zip of the source tree under ``STRADA-<version>/`` (cached per version for the life of the process)."""
    if version in _cache:
        return _cache[version]
    buf = io.BytesIO()
    top = f"STRADA-{version.replace(' ', '-')}/"
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for dp, dn, fn in os.walk(root):
            dn[:] = [d for d in dn if d not in SKIP_DIRS]
            rel = os.path.relpath(dp, root)
            for f in fn:
                if f in SKIP_FILES or any(fnmatch.fnmatch(f, g) for g in SKIP_GLOBS):
                    continue
                arc = top + (f if rel == "." else os.path.join(rel, f)).replace(os.sep, "/")
                z.write(os.path.join(dp, f), arc)
    _cache[version] = buf.getvalue()
    return _cache[version]
