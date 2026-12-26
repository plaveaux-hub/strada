"""Lint: HTML built in JavaScript must escape text coming from data (ISO 25010 audit, REC-02).

Every template literal or string concatenation that contains HTML tags is scanned. An
interpolation of a data field that usually holds free text (name, label, description, message…)
must go through an escaping helper (escHtml / escAttr, or a page's own esc / escapeHtml).
Reviewed exceptions (values that are HTML on purpose) are listed below with a reason.
"""
import glob
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

TEXT = (r"(name|label|title|term|text|description|desc|message|msg|error|err|quote|excerpt|reason|note|notes|"
        r"summary|definition|display_name|username|comment|content|rationale|why|statement|filename|detail|"
        r"details|narrative|hint|full_name|ou_name|email|abbreviation|example|source|owner|author|caption|"
        r"question|answer|subject|body|domain|category|evidence|explanation|justification|recommendation|"
        r"warning|label_en|label_fr|re_name|dc_name|node_name|proposed_name|proposed_desc|final_name|"
        r"final_desc|analyst_note|raw_excerpt|context|purpose|objective|comment_text)")
ESCAPED = re.compile(r"^\s*(esc\w*|_esc\w*|escHtml|escAttr|escapeHtml|_e|h|safe\w*|encodeURIComponent|Number|"
                     r"parseInt|parseFloat|Math\.)\s*\(")
FIELD = re.compile(r"[\w$]+(\??\.[\w$]+|\[[^\]]+\])*\." + TEXT + "|" + TEXT)

# (template, expression): reviewed, safe
ALLOWED = {
    ("decisions/detail.html", "content"),       # HTML assembled from escaped parts just above
    ("glossary/term_detail.html", "t.abbreviation ? ' (' + escapeHtml(t.abbreviation) + ')' : ''"),
}


def _scripts(path, src):
    if path.endswith(".js"):
        yield 0, src
        return
    for m in re.finditer(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", src, re.S):
        yield m.start(1), m.group(1)


def _findings():
    out = []
    files = glob.glob(os.path.join(ROOT, "web/templates/**/*.html"), recursive=True) + \
        glob.glob(os.path.join(ROOT, "web/static/js/*.js"))
    for path in files:
        if path.endswith(".min.js"):
            continue
        rel = os.path.relpath(path, os.path.join(ROOT, "web/templates")).replace(os.sep, "/")
        src = open(path, encoding="utf-8", errors="ignore").read()
        for off, js in _scripts(path, src):
            for bm in re.finditer(r"`((?:[^`\\]|\\.)*)`", js, re.S):
                lit = bm.group(1)
                if not re.search(r"<[a-zA-Z/]", lit):
                    continue
                for im in re.finditer(r"\$\{((?:[^{}]|\{[^{}]*\})*)\}", lit):
                    expr = im.group(1).strip()
                    if ESCAPED.match(expr) or (rel, expr) in ALLOWED:
                        continue
                    core = re.split(r"\s*(\|\||\?\?|\?)\s*", expr)[0].strip()
                    if FIELD.fullmatch(core):
                        line = src[:off + bm.start() + im.start()].count("\n") + 1
                        out.append(f"{rel}:{line}: ${{{expr}}}")
    return out


def test_html_built_in_javascript_escapes_text_fields():
    found = _findings()
    assert not found, "unescaped text in HTML built by JavaScript — wrap with escHtml():\n" + "\n".join(found)


def test_escape_helpers_are_defined_before_page_content():
    base = open(os.path.join(ROOT, "web/templates/base.html"), encoding="utf-8").read()
    assert base.index("function escHtml(") < base.index("{% block content %}")
    assert base.index("function escAttr(") < base.index("{% block content %}")
