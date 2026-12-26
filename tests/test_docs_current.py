"""The living documentation follows the code (25 December 2026): a document that names a file which no longer exists, or a
code map that no longer matches the routes and tables, misleads whoever reads it next — person or assistant."""
import importlib.util
import pathlib
import re

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
NOTES = ROOT / "IA Markdowns"
# Specifications, reviews and audits stay with the author: a published note may name one that a clone does not have.
PRIVATE = re.compile(r"(SPEC|REVIEW|ISO25010|AUDIT|CALIBRATION)[-_]|(PROJECT-INSTRUCTIONS|CONVERSATIONS)\.md")
pytestmark = pytest.mark.skipif(not (NOTES / "CODE-MAP.md").exists(), reason="notes not shipped")
# Records say what was true on their date: they are not checked.
HISTORY = {"CONTEXT-ai-architecture.md", "CONTEXT-ui-design-system.md"}
FILE = re.compile(r"`((?:[\w.-]+/)*[\w.-]+\.(?:py|html|js|css|owl|json|yaml|bat|sh|md))`")
# Named in the documents, created on the user's machine or kept outside the repository.
ELSEWHERE = {"_attic/BACKLOG_PHASES_until_2026-12-13.md"}


def _living():
    yield from (ROOT / n for n in ("README.md", "INSTALL.md", "POSTGRES_SETUP.md", "scripts/README.md"))
    yield from (f for f in sorted(NOTES.glob("CONTEXT-*.md")) if f.name not in HISTORY)
    yield from (NOTES / "ARCHITECTURE.md", NOTES / "BACKLOG_PHASES.md")
    yield from sorted((ROOT / "packages").glob("*/CONTEXT.md"))


def _code_map():
    spec = importlib.util.spec_from_file_location("code_map", ROOT / "scripts" / "code_map.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_living_documents_name_existing_files():
    top = [d for d in ROOT.iterdir() if d.is_dir() and d.name in (
        "api", "core", "packages", "web", "migrations", "data", "scripts", "tools", "seeds", "tests", "locales",
        "LLM_ModelFiles", "IA Markdowns", "Guides", ".github")]
    paths = {p.relative_to(ROOT).as_posix() for d in top for p in d.rglob("*") if p.is_file()}
    paths |= {p.name for p in ROOT.iterdir() if p.is_file()}
    missing = []
    for doc in _living():
        for name in FILE.findall(doc.read_text(encoding="utf-8")):
            clean = name.removeprefix("../")
            if clean not in ELSEWHERE and not PRIVATE.match(clean) and not any(p == clean or p.endswith("/" + clean) for p in paths):
                missing.append(f"{doc.relative_to(ROOT).as_posix()}: {name}")
    assert missing == []


def test_every_note_is_in_the_index():
    index = (NOTES / "CONTEXT-INDEX.md").read_text(encoding="utf-8")
    notes = [f.name for f in NOTES.glob("*.md") if not f.name.startswith("ISO25010_Audit_") and f.name != "CONTEXT-INDEX.md"]
    assert [n for n in notes if n not in index] == []


def test_code_map_is_up_to_date():
    m = _code_map()
    assert m.OUT.read_text(encoding="utf-8") == m.build(), "Run: python scripts/code_map.py"


def test_code_map_lists_the_routes_of_the_application():
    from api.main import app
    served = {(m.upper(), p) for p, ops in app.openapi()["paths"].items() for m in ops}
    listed = set(re.findall(r"^- `([A-Z]+) (\S+)` →", _code_map().build(), re.M))
    simple = {(m, re.sub(r":path}", "}", p)) for m, p in listed}
    assert sorted(served - simple - listed) == []
