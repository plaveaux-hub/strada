"""An `async def` route runs on the event loop: a slow synchronous call inside it freezes the whole
server for every user (second browser never got the login page, 25 Nov 2026). Slow work in an
async route must go through `await run_in_threadpool(...)` (or the route must be a plain `def`)."""
import ast
import glob

SLOW = {
    "llm_call", "_call_llm", "call_llm", "extract_vocab_candidates", "run_analyze", "run_cluster",
    "run_purge", "run_reindex", "extract_signals_from_ticket", "ingest_ticket", "import_org_units",
    "preview_import", "parse_to_staging", "run_ai_batch", "import_stakeholders", "propose",
    "scan_definitions_for_usage", "scan_documents_for_terms", "process_raw_email",
    "_triage_single", "triage_document", "classify_document", "extract_text", "parse_document",
    "execute_analysis_run", "reparse_document",
}


def _offenders():
    out = []
    files = glob.glob("api/routes/*.py") + glob.glob("packages/*/api/*.py") + glob.glob("packages/*/routes/*.py")
    for f in files:
        tree = ast.parse(open(f, encoding="utf-8").read())
        for fn in ast.walk(tree):
            if not isinstance(fn, ast.AsyncFunctionDef):
                continue
            wrapped = set()
            for c in ast.walk(fn):
                if isinstance(c, ast.Call) and ast.unparse(c.func).endswith("run_in_threadpool"):
                    wrapped.update(id(x) for x in ast.walk(c))
            for c in ast.walk(fn):
                if isinstance(c, ast.Call) and id(c) not in wrapped:
                    name = ast.unparse(c.func).split(".")[-1]
                    if name in SLOW:
                        out.append(f"{f}:{c.lineno} {fn.name} -> {name}")
    return out


def test_no_slow_sync_call_on_the_event_loop():
    assert _offenders() == []
