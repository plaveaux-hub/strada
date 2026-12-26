"""Allow-list HTML sanitizer for rich text typed in the editor (glossary definitions, examples).

Rich text is stored as HTML and shown as HTML. Without a filter, a glossary writer could store
a <script> or an onerror= attribute that runs in every reader's session (stored XSS).
Standard library only (html.parser): no new dependency for on-premise installs.
"""
from __future__ import annotations

import html
import re
from html.parser import HTMLParser

ALLOWED_TAGS = {
    "p", "br", "strong", "b", "em", "i", "u", "s", "strike", "sub", "sup", "span",
    "ul", "ol", "li", "blockquote", "code", "pre", "h1", "h2", "h3", "h4", "a", "hr",
}
VOID_TAGS = {"br", "hr"}
DROP_CONTENT = {"script", "style", "iframe", "object", "embed", "template", "noscript", "svg", "math"}
ALLOWED_ATTRS = {"a": {"href", "title"}, "*": {"class"}}
_SAFE_CLASS = re.compile(r"^(ql-[\w-]+)( ql-[\w-]+)*$")
_SAFE_HREF = re.compile(r"^(https?:|mailto:|/|#)", re.I)


class _Cleaner(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.open: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in DROP_CONTENT:
            self.skip += 1
            return
        if self.skip or tag not in ALLOWED_TAGS:
            return
        kept = []
        allowed = ALLOWED_ATTRS.get(tag, set()) | ALLOWED_ATTRS["*"]
        for name, value in attrs:
            name = (name or "").lower()
            value = value or ""
            if name not in allowed:
                continue
            if name == "href" and not _SAFE_HREF.match(value.strip()):
                continue
            if name == "class" and not _SAFE_CLASS.match(value.strip()):
                continue
            kept.append(f' {name}="{html.escape(value, quote=True)}"')
        if tag == "a":
            kept.append(' rel="noopener noreferrer"')
        self.out.append(f"<{tag}{''.join(kept)}>")
        if tag not in VOID_TAGS:
            self.open.append(tag)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in DROP_CONTENT:
            self.skip = max(0, self.skip - 1)
            return
        if self.skip or tag not in ALLOWED_TAGS or tag in VOID_TAGS or tag not in self.open:
            return
        while self.open:
            t = self.open.pop()
            self.out.append(f"</{t}>")
            if t == tag:
                break

    def handle_data(self, data):
        if not self.skip:
            self.out.append(html.escape(data, quote=False))

    def close(self):
        super().close()
        while self.open:
            self.out.append(f"</{self.open.pop()}>")


def sanitize_html(value) -> str:
    """Return the HTML with only allowed tags and attributes; everything else is dropped or escaped."""
    if not value:
        return ""
    cleaner = _Cleaner()
    cleaner.feed(str(value))
    cleaner.close()
    return "".join(cleaner.out)


def json_for_script(value: str) -> str:
    """Make an already serialised JSON string safe inside <script>: no </script>, no <!--, no U+2028."""
    return (str(value).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
            .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029"))
