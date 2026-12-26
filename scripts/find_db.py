"""
find_db.py
==========
Finds all SQLite files in the STRADA directory
and identifies which one contains the glossary / project data.

Usage:  python scripts/find_db.py
"""
import os
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

def check_sqlite(path: str) -> dict:
    """Return info about a SQLite file."""
    size = os.path.getsize(path)
    result = {"path": path, "size_kb": round(size / 1024, 1), "tables": [], "glossary_terms": 0, "projects": 0, "error": None}
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2)
        tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
        result["tables"] = tables
        if "glossary_terms" in tables:
            result["glossary_terms"] = con.execute("SELECT COUNT(*) FROM glossary_terms").fetchone()[0]
        if "projects" in tables:
            result["projects"] = con.execute("SELECT COUNT(*) FROM projects").fetchone()[0]
        con.close()
    except Exception as e:
        result["error"] = str(e)
    return result

# Walk the whole Strada directory
print(f"Scanning {ROOT} for SQLite files...\n")
found = []
for dirpath, _, files in os.walk(ROOT):
    # Skip venv / node_modules
    if any(x in dirpath for x in ["node_modules", ".git", "__pycache__", "anaconda"]):
        continue
    for fname in files:
        if fname.endswith((".db", ".sqlite", ".sqlite3")):
            found.append(os.path.join(dirpath, fname))

if not found:
    print("No SQLite files found.")
    sys.exit(1)

print(f"Found {len(found)} SQLite file(s):\n")
best = None
for path in found:
    info = check_sqlite(path)
    marker = ""
    if info["glossary_terms"] > 0 or info["projects"] > 0:
        marker = "  ◄── THIS ONE"
        best = path
    print(f"  {info['path']}")
    print(f"    Size: {info['size_kb']} KB  |  Tables: {len(info['tables'])}  |  glossary_terms: {info['glossary_terms']}  |  projects: {info['projects']}{marker}")
    if info["error"]:
        print(f"    ERROR: {info['error']}")
    print()

if best:
    print(f"Recommended: use --db \"{best}\"")
else:
    print("No file with STRADA data found. Check if the server has ever been started.")
