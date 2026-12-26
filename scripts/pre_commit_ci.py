#!/usr/bin/env python3
"""
scripts/pre_commit_ci.py — CI wrapper for STRADA pre-commit checks.

Runs checks 1–4 from scripts/pre-commit on files passed as command-line
arguments (instead of git-staged files). Called by .github/workflows/ci.yml.

Usage:
    python scripts/pre_commit_ci.py file1.py file2.html ...

Exits 0 on success, 1 if any check fails.
"""

import sys
import os

# Add project root to path so we can import from scripts/pre-commit
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Import check functions from the pre-commit script
# We load it as a module by reading and exec-ing (it has no .py extension)
import importlib.util
import types

_script_path = os.path.join(os.path.dirname(__file__), "pre-commit")
_spec = importlib.util.spec_from_loader(
    "pre_commit_hook",
    loader=None,
    origin=_script_path,
)
_mod = types.ModuleType("pre_commit_hook")
with open(_script_path) as f:
    exec(compile(f.read(), _script_path, "exec"), _mod.__dict__)

check_xss             = _mod.check_xss
check_json_loads      = _mod.check_json_loads
check_silent_exceptions = _mod.check_silent_exceptions
check_jinja_in_script = _mod.check_jinja_in_script
BOLD  = _mod.BOLD
RED   = _mod.RED
YELLOW = _mod.YELLOW
GREEN  = _mod.GREEN
RESET  = _mod.RESET


def main():
    files = sys.argv[1:]
    if not files:
        print("No files provided — nothing to check.")
        sys.exit(0)

    # Filter to only existing files (deleted files may appear in git diff output)
    files = [f for f in files if os.path.isfile(f)]
    if not files:
        print("All provided files have been deleted — nothing to check.")
        sys.exit(0)

    all_clean = True

    xss = check_xss(files)
    if xss:
        print(f'\n{BOLD}{RED}❌ XSS RISK — innerHTML without escHtml() ({len(xss)} occurrence(s)){RESET}')
        for issue in xss:
            print(issue)
        all_clean = False
    else:
        print(f'{GREEN}✅ Check 1 — XSS: passed{RESET}')

    jl = check_json_loads(files)
    if jl:
        print(f'\n{BOLD}{YELLOW}⚠️  Check 2 — json.loads without safe_json_field ({len(jl)} file(s)){RESET}')
        for issue in jl:
            print(issue)
        all_clean = False
    else:
        print(f'{GREEN}✅ Check 2 — json.loads: passed{RESET}')

    se = check_silent_exceptions(files)
    if se:
        print(f'\n{BOLD}{YELLOW}⚠️  Check 3 — Silent exceptions ({len(se)} occurrence(s)){RESET}')
        for issue in se[:10]:
            print(issue)
        all_clean = False
    else:
        print(f'{GREEN}✅ Check 3 — Silent exceptions: passed{RESET}')

    ji = check_jinja_in_script(files)
    if ji:
        print(f'\n{BOLD}{RED}❌ Check 4 — Jinja2 in <script> ({len(ji)} occurrence(s)){RESET}')
        for issue in ji[:10]:
            print(issue)
        all_clean = False
    else:
        print(f'{GREEN}✅ Check 4 — Jinja2-in-script: passed{RESET}')

    if not all_clean:
        print(f'\n{BOLD}{RED}CI checks failed. Fix the issues above.{RESET}')
        sys.exit(1)

    print(f'\n{GREEN}{BOLD}All checks passed.{RESET}')
    sys.exit(0)


if __name__ == "__main__":
    main()
