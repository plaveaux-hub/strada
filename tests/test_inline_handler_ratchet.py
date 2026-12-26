"""AUD-02: the script CSP has no 'unsafe-inline' any more, so the browser would refuse

- an inline event handler (onclick="…", in a template, in HTML built by JavaScript or by Python);
- an inline <script> without the nonce of the response;
- a javascript: URL.

Use the data-on-<event> attributes of web/static/js/actions.js, and nonce="{{ csp_nonce() }}" on <script>."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TPL = ROOT / "web" / "templates"
EVENTS = (r"(?:click|dblclick|change|input|submit|reset|select|key\w+|mouse\w+|focus\w*|blur|load|error|abort|"
          r"scroll|wheel|drag\w*|drop|paste|copy|cut|contextmenu|toggle|touch\w+|pointer\w+|animation\w+|"
          r"transition\w+|beforeunload|unload|resize|invalid|search)")
HANDLER = re.compile(r"""\son""" + EVENTS + r"""(?:\s*=\s*\\?["']|=[^\s>"'=])""", re.I)
SCRIPT_TAG = re.compile(r"<script(?=[\s>])[^>]*>", re.I)


def _sources():
    for p in sorted(TPL.rglob("*.html")):
        yield p, p.read_text(encoding="utf-8")
    for p in sorted((ROOT / "web" / "static" / "js").rglob("*.js")):
        if "vendor" in p.parts or p.name.endswith(".min.js") or p.name == "actions.js":
            continue
        yield p, p.read_text(encoding="utf-8")
    for folder in ("api", "core", "packages"):
        for p in sorted((ROOT / folder).rglob("*.py")):
            if "tests" in p.parts:
                continue
            yield p, p.read_text(encoding="utf-8")


def test_no_inline_event_handler_anywhere():
    bad = []
    for p, s in _sources():
        for m in HANDLER.finditer(s):
            line = s[s.rfind("\n", 0, m.start()) + 1:s.find("\n", m.start())]
            if p.suffix == ".py" and (line.lstrip().startswith("#") or '"""' in line or "e.g." in line):
                continue
            if p.suffix == ".py" and not re.search(r"""['"]\s*<|<[a-z]""", line):
                continue                               # prose about handlers, not HTML
            bad.append(f"{p.relative_to(ROOT)}:{s.count(chr(10), 0, m.start()) + 1}")
    assert not bad, f"inline event handlers (blocked by the CSP): {bad[:20]}"


def test_every_script_tag_carries_the_nonce():
    bad = []
    for p in sorted(TPL.rglob("*.html")):
        s = p.read_text(encoding="utf-8")
        for m in SCRIPT_TAG.finditer(s):
            tag = m.group(0)
            if "csp_nonce()" not in tag and 'type="application/json"' not in tag:
                bad.append(f"{p.relative_to(ROOT)}:{s.count(chr(10), 0, m.start()) + 1}")
    assert not bad, f"<script> without nonce: {bad[:20]}"


def test_no_javascript_urls():
    bad = [str(p.relative_to(ROOT)) for p, s in _sources() if re.search(r"""(href|src|action)\s*=\s*["']javascript:""", s, re.I)]
    assert not bad, bad


def test_actions_script_is_loaded_in_the_head():
    base = (TPL / "base.html").read_text(encoding="utf-8")
    head = base[:base.find("</head>")]
    assert "/static/js/actions.js" in head
