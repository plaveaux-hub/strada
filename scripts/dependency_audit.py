#!/usr/bin/env python3
"""Check STRADA's pinned dependencies against the public vulnerability databases.

    python scripts/dependency_audit.py            # audit requirements.txt with constraints.txt
    python scripts/dependency_audit.py --strict   # exit 1 on any finding (for a release gate)

Uses pip-audit (pip install pip-audit). Run it before each release and after updating
constraints.txt (ISO 25010 audit, REC-05). Known and accepted findings are listed in
KNOWN below with the reason; they are reported but do not fail --strict.
"""
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core.ai_json import safe_json_field

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# advisory id -> why it is accepted for now
KNOWN = {
    # chromadb 1.5.9 — no fixed release published (28 Nov 2026). STRADA runs Chroma embedded
    # (SQLite mode, no Chroma HTTP server exposed); re-check at every release.
    "PYSEC-2026-311": "chromadb, embedded mode, no fix released",
    "PYSEC-2026-3813": "chromadb, embedded mode, no fix released",
    "PYSEC-2026-3814": "chromadb, embedded mode, no fix released",
    "PYSEC-2026-3815": "chromadb, embedded mode, no fix released",
}


def main() -> int:
    strict = "--strict" in sys.argv
    try:
        import pip_audit  # noqa: F401
    except ImportError:
        print("pip-audit is not installed: pip install pip-audit")
        return 2
    # requirements pinned by the constraints: one file with exact versions
    pins = {}
    for line in open(os.path.join(ROOT, "constraints.txt"), encoding="utf-8"):
        line = line.split("#")[0].strip()
        if "==" in line:
            pins[line.split("==")[0].strip().lower()] = line
    reqs = []
    for line in open(os.path.join(ROOT, "requirements.txt"), encoding="utf-8"):
        name = line.split("#")[0].strip()
        if not name:
            continue
        base = name.split("[")[0].split(">")[0].split("=")[0].split("<")[0].strip().lower()
        reqs.append(pins.get(base, name))
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as fh:
        fh.write("\n".join(reqs))
        path = fh.name
    try:
        out = subprocess.run([sys.executable, "-m", "pip_audit", "-r", path, "--format", "json",
                              "--progress-spinner", "off"], capture_output=True, text=True)
    finally:
        os.unlink(path)
    try:
        data = safe_json_field(out.stdout, default={})
    except ValueError:
        print(out.stdout, out.stderr)
        return 2
    new = 0
    for dep in data.get("dependencies", []):
        for v in dep.get("vulns", []):
            tag = "accepted" if v["id"] in KNOWN else "NEW"
            new += tag == "NEW"
            print(f"[{tag}] {dep['name']} {dep['version']} {v['id']} fix: {', '.join(v.get('fix_versions') or []) or '-'}"
                  + (f" — {KNOWN[v['id']]}" if v["id"] in KNOWN else ""))
    print(f"{new} new finding(s)")
    return 1 if (strict and new) else 0


if __name__ == "__main__":
    sys.exit(main())
