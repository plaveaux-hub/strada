"""
core/i18n.py — Internationalisation for STRADA.

Usage in routes:
    from core.i18n import get_translator
    t = get_translator(lang)
    msg = t("Save")

Usage in Jinja2 (via install_gettext_translations):
    {{ _("Save") }}
    {{ _("%(n)s items", n=count) }}

Supported languages: en (default), fr, nl, de, it, pt, es
Adding a new language:
    1. Run: pybabel init -i locales/messages.pot -d locales -l de
    2. Edit locales/de/LC_MESSAGES/messages.po
    3. Restart STRADA: the catalogue is compiled when it is missing or older than the .po
"""

from markupsafe import Markup
import gettext
import logging
import os
from functools import lru_cache

logger = logging.getLogger("strada.i18n")

LOCALES_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "locales")
SUPPORTED_LANGUAGES = ["en", "fr", "nl", "de", "it", "pt", "es"]
DEFAULT_LANGUAGE = "en"


def _compile_if_needed(lang: str) -> None:
    """Build messages.mo from messages.po when it is missing or older: the compiled files are not in git, so a clone of
    the repository would otherwise show English only."""
    base = os.path.join(LOCALES_DIR, lang, "LC_MESSAGES", "messages")
    po, mo = base + ".po", base + ".mo"
    if not os.path.exists(po) or (os.path.exists(mo) and os.path.getmtime(mo) >= os.path.getmtime(po)):
        return
    try:
        from babel.messages import mofile, pofile
        with open(po, "rb") as src:
            catalog = pofile.read_po(src, locale=lang)
        tmp = f"{mo}.{os.getpid()}.tmp"
        with open(tmp, "wb") as out:
            mofile.write_mo(out, catalog)
        os.replace(tmp, mo)
    except Exception as exc:          # a read-only folder or a damaged catalogue must not stop the page
        logger.warning("Translations of '%s' not compiled: %s", lang, exc)


@lru_cache(maxsize=8)
def _load_translation(lang: str) -> gettext.GNUTranslations:
    """Load and cache a compiled .mo translation for the given language."""
    if lang not in SUPPORTED_LANGUAGES:
        lang = DEFAULT_LANGUAGE
    _compile_if_needed(lang)
    try:
        t = gettext.translation(
            domain="messages",
            localedir=LOCALES_DIR,
            languages=[lang],
        )
        return t
    except FileNotFoundError:
        # Fallback: identity translation (returns msgid as-is)
        return gettext.NullTranslations()


def get_translator(lang: str = DEFAULT_LANGUAGE):
    """Return a gettext function for the given language."""
    return _load_translation(lang).gettext


def install_on_environment(jinja_env, lang: str = DEFAULT_LANGUAGE):
    """
    Install gettext translations on the shared Jinja2 Environment.

    NOTE: Jinja2's install_gettext_translations() mutates the env globals
    (sets globals['_'], globals['gettext'], globals['ngettext']).  With a
    single-threaded Uvicorn worker this is safe; with multiple workers each
    process has its own env, so it remains correct.  For multi-threaded
    setups the caller (middleware) must serialise or use per-request overlays.

    Called once per request from the auth middleware.
    """
    translation = _load_translation(lang)
    jinja_env.install_gettext_translations(translation, newstyle=True)


def get_translation_globals(lang: str = DEFAULT_LANGUAGE) -> dict:
    """
    Return a dict of gettext callables suitable for injection into a
    Jinja2 template context (per-request override of env globals).

    Usage in a route:
        extra = get_translation_globals(request.state.lang)
        return templates.TemplateResponse("page.html", {"request": request, **extra})

    The callables behave like Jinja's own "newstyle" gettext: the translated text is
    returned as ``Markup`` (message ids and translations are authored by the developers and
    translators, so entities such as ``&times;``, ``&nbsp;`` or ``&amp;`` in them are meant as
    HTML), and keyword arguments are substituted with HTML escaping, so
    ``{{ _("Hello %(name)s", name=user_input) }}`` stays XSS-safe. Without keyword arguments no
    ``%`` formatting is applied, so a literal "%" in a message needs no doubling.

    Returning a plain ``str`` here made autoescape double-escape those entities and print
    "&times;" / "&nbsp;" / "&amp;" literally in the page.
    """
    translation = _load_translation(lang)

    def gettext(message, **variables):
        rv = Markup(translation.gettext(message))
        return rv % variables if variables else rv

    def ngettext(singular, plural, n, **variables):
        rv = Markup(translation.ngettext(singular, plural, n))
        variables.setdefault("num", n)
        return rv % variables if "%(" in rv else rv

    return {"_": gettext, "gettext": gettext, "ngettext": ngettext}


def get_lang_from_request(request) -> str:
    """
    Resolve the language for a request.
    Priority: 1) request.state.lang (set by the auth middleware from the
    user's DB profile)  2) user object on request.state, if present
    3) Accept-Language header  4) default

    NOTE: request.state.user is not populated anywhere in this codebase —
    only request.state.lang is (in the auth middleware, from the user's
    actual profile setting). The request.state.user branch is kept as a
    defensive fallback in case a future middleware starts setting it, but
    request.state.lang must be checked first: without it, this function
    silently ignored the user's configured language and fell back to the
    browser's Accept-Language header instead, e.g. always producing French
    output for a French-locale browser even when the account's STRADA
    language preference was explicitly set to English.
    """
    # 1. Already resolved by the auth middleware from the user's DB profile
    state_lang = getattr(request.state, "lang", None)
    if state_lang in SUPPORTED_LANGUAGES:
        return state_lang

    # 2. User preference stored directly on request.state (defensive fallback)
    user = getattr(request.state, "user", None)
    if user and getattr(user, "language", None) in SUPPORTED_LANGUAGES:
        return user.language

    # 3. Accept-Language header
    accept = request.headers.get("accept-language", "")
    for part in accept.split(","):
        lang = part.split(";")[0].strip()[:2].lower()
        if lang in SUPPORTED_LANGUAGES:
            return lang

    return DEFAULT_LANGUAGE
