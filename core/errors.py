"""Error messages sent to the browser (ISO 25010 audit, REC-04).

An unexpected exception can carry file paths, SQL, library versions or data. The client gets a
short reference; the full exception, with its traceback, goes to the server log under the same
reference so that an administrator can find it.
"""
import logging
import secrets

_log = logging.getLogger("strada.errors")


def internal_error_ref(exc: BaseException) -> str:
    """Log `exc` with a reference and return the text to show instead of the exception."""
    ref = secrets.token_hex(3)
    _log.error("internal error ref=%s: %s", ref, exc, exc_info=(type(exc), exc, exc.__traceback__))
    return f"internal error (reference {ref} in the server log)"
