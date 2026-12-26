"""Q-09: the interface must work without internet access (on-premise deployments): no template may
load a script, a stylesheet or a font from another host, and every vendored file must exist."""
import pathlib
import re

TEMPLATES = pathlib.Path("web/templates")
STATIC = pathlib.Path("web/static")
EXTERNAL = re.compile(r"""(?:src|href)\s*=\s*["']https?://[^"']+\.(?:js|css|woff2?)\b|["']https?://(?:cdn\.jsdelivr\.net|cdnjs\.cloudflare\.com|fonts\.googleapis\.com|fonts\.gstatic\.com)""")
VENDORED = re.compile(r"""["'](/static/vendor/[^"'?]+)""")


def test_no_template_loads_assets_from_another_host():
    offenders = []
    for path in TEMPLATES.rglob("*.html"):
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if EXTERNAL.search(line):
                offenders.append(f"{path}:{n}")
    assert offenders == []


def test_every_vendored_file_referenced_exists():
    missing = set()
    for path in TEMPLATES.rglob("*.html"):
        for ref in VENDORED.findall(path.read_text(encoding="utf-8")):
            if not (STATIC / ref[len("/static/"):]).is_file():
                missing.add(ref)
    assert missing == set()


def test_periodic_schedulers_do_not_run_during_the_test_suite():
    """A scheduler thread polling the shared test connection made unrelated tests fail at random."""
    import os
    import threading

    from api.main import create_app
    assert os.environ.get("STRADA_DISABLE_SCHEDULERS") == "1"
    create_app()
    names = " ".join(t.name.lower() for t in threading.enumerate())
    for word in ("email-ingest", "drift", "digest", "ticket", "reindex"):
        assert word not in names, names
