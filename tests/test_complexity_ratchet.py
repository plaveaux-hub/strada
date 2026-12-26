"""Complexity ratchet (ISO 25010 audit, REC-07).

Cyclomatic complexity is approximated with the standard library (1 + branches, boolean operators,
comprehension filters, except clauses). Functions above LIMIT that existed at the audit are listed
in BASELINE with their value: they may only go down. Any other function above LIMIT fails the test.
Split a function when you next touch it, then lower or remove its baseline entry.
"""
import ast
import glob
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIMIT = 30
BASELINE_FILE = os.path.join(os.path.dirname(__file__), "complexity_baseline.txt")

_BRANCHES = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.IfExp, ast.ExceptHandler, ast.With,
             ast.AsyncWith, ast.Assert, ast.match_case)


def _complexity(fn) -> int:
    n = 1
    for node in ast.walk(fn):
        if node is not fn and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        if isinstance(node, _BRANCHES):
            n += 1
        elif isinstance(node, ast.BoolOp):
            n += len(node.values) - 1
        elif isinstance(node, ast.comprehension):
            n += 1 + len(node.ifs)
    return n


def measure() -> dict:
    out = {}
    for pattern in ("api/**/*.py", "core/**/*.py", "packages/**/*.py"):
        for path in glob.glob(os.path.join(ROOT, pattern), recursive=True):
            rel = os.path.relpath(path, ROOT).replace(os.sep, "/")
            if "/tests/" in rel or os.path.basename(rel).startswith("test_"):
                continue
            try:
                tree = ast.parse(open(path, encoding="utf-8").read())
            except SyntaxError:
                continue
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    c = _complexity(node)
                    if c > LIMIT:
                        key = f"{rel}::{node.name}"
                        out[key] = max(out.get(key, 0), c)
    return out


def _baseline() -> dict:
    base = {}
    for line in open(BASELINE_FILE, encoding="utf-8"):
        line = line.strip()
        if line and not line.startswith("#"):
            key, value = line.rsplit(" ", 1)
            base[key] = int(value)
    return base


def test_no_new_complex_function_and_none_grows():
    base, now = _baseline(), measure()
    new = {k: v for k, v in now.items() if k not in base}
    grown = {k: (base[k], v) for k, v in now.items() if k in base and v > base[k]}
    assert not new, f"functions above complexity {LIMIT} — split them: {new}"
    assert not grown, f"functions more complex than at the audit (baseline, now): {grown}"


if __name__ == "__main__":        # regenerate the baseline: python tests/test_complexity_ratchet.py
    with open(BASELINE_FILE, "w", encoding="utf-8") as fh:
        fh.write("# function complexity (approximate) at or below which it may stay — lower it when you split one\n")
        for k, v in sorted(measure().items()):
            fh.write(f"{k} {v}\n")
