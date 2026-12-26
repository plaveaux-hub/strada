"""
STRADA — Supported languages configuration.

Single source of truth for all language-aware features:
  - Glossary auto-translation
  - Corpus run glossary routing
  - i18n UI
"""

# Languages for which glossary auto-translation is supported
SUPPORTED_LANGUAGES: list[str] = ["en", "fr", "nl", "de", "es", "it", "pt"]

LANGUAGE_NAMES: dict[str, str] = {
    "en": "English",
    "fr": "Français",
    "nl": "Nederlands",
    "de": "Deutsch",
    "es": "Español",
    "it": "Italiano",
    "pt": "Português",
}

# Source language for auto-translation (definitions are authored in EN by default)
TRANSLATION_SOURCE_LANGUAGE = "en"

# Fallback chain when a document language is not in SUPPORTED_LANGUAGES
# (e.g. Arabic, Chinese, Japanese → use English glossary)
FALLBACK_LANGUAGE = "en"
