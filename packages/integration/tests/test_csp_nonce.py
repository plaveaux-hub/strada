"""AUD-02: the script CSP carries a per-response nonce and no 'unsafe-inline'; every inline script of a
rendered page carries that nonce, and no inline event handler is rendered."""
import re


def _csp(resp):
    return dict(part.strip().split(" ", 1) for part in resp.headers["content-security-policy"].split(";") if part.strip())


def test_pages_carry_the_response_nonce(auth_client):
    seen = set()
    for path in ("/projects/", "/admin/settings", "/profile"):
        r = auth_client.get(path)
        if r.status_code != 200 or "text/html" not in r.headers.get("content-type", ""):
            continue
        csp = _csp(r)
        assert "'unsafe-inline'" not in csp["script-src"] and csp["script-src-attr"] == "'none'"
        nonce = re.search(r"'nonce-([^']+)'", csp["script-src"]).group(1)
        seen.add(nonce)
        tags = re.findall(r"<script\b[^>]*>", r.text)
        assert tags and all(f'nonce="{nonce}"' in t for t in tags), [t for t in tags if nonce not in t][:3]
        assert not re.search(r"""\son(click|change|submit|input|key\w+|mouse\w+)=["']""", r.text)
    assert len(seen) >= 2                                   # a fresh nonce per response
