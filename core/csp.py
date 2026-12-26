"""
core/csp.py — per-response nonce for the script Content-Security-Policy (AUD-02).

The security-headers middleware draws a fresh nonce for every request, keeps it in a context variable for
the templates (``{{ csp_nonce() }}`` on every <script> tag) and sends it in the CSP header. Inline event
handlers are gone (web/static/js/actions.js), so script-src no longer needs 'unsafe-inline'.
"""
from __future__ import annotations

import secrets
from contextvars import ContextVar

_NONCE: ContextVar[str] = ContextVar("strada_csp_nonce", default="")


def new_nonce() -> str:
    value = secrets.token_urlsafe(18)
    _NONCE.set(value)
    return value


def csp_nonce() -> str:
    """The nonce of the response being rendered ("" outside a request)."""
    return _NONCE.get()


# FastAPI's own API documentation pages (Swagger UI, ReDoc) ship an inline bootstrap script and load from
# their CDN: they keep the former policy. They render no project data.
DOC_PATHS = ("/docs", "/docs/oauth2-redirect", "/redoc")


def policy(nonce: str, path: str = "") -> str:
    if path in DOC_PATHS:
        return (
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline' cdn.jsdelivr.net; "
            "style-src 'self' 'unsafe-inline' cdn.jsdelivr.net fonts.googleapis.com; "
            "img-src 'self' data: fastapi.tiangolo.com cdn.redoc.ly; "
            "font-src 'self' fonts.gstatic.com; worker-src 'self' blob:; "
            "frame-ancestors 'none'; object-src 'none'; base-uri 'self'; form-action 'self';"
        )
    return (
        "default-src 'self'; "
        f"script-src 'self' 'nonce-{nonce}' cdn.jsdelivr.net cdnjs.cloudflare.com; "
        "script-src-attr 'none'; "
        "style-src 'self' 'unsafe-inline' cdn.jsdelivr.net cdnjs.cloudflare.com fonts.googleapis.com fonts.gstatic.com; "
        "img-src 'self' data:; "
        "font-src 'self' cdn.jsdelivr.net fonts.googleapis.com fonts.gstatic.com; "
        "connect-src 'self' cdn.jsdelivr.net cdnjs.cloudflare.com fonts.googleapis.com fonts.gstatic.com; "
        "frame-ancestors 'none'; "
        "object-src 'none'; base-uri 'self'; form-action 'self';"
    )
