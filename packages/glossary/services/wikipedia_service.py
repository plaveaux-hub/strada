"""
Wikipedia lookup service for glossary term definitions.

Uses the Wikipedia REST API (free, no key required) to search for term
definitions in the user's language. Returns candidate definitions that
can be imported into the glossary.

API docs: https://en.wikipedia.org/api/rest_v1/
"""

import urllib.request
import urllib.parse
import logging
from core.ai_json import safe_json_field
import html
import re
from typing import List, Optional

logger = logging.getLogger(__name__)


# Map STRADA language codes to Wikipedia language subdomains
WIKI_LANG_MAP = {
    "en": "en",
    "fr": "fr",
    "nl": "nl",
    "de": "de",
    "es": "es",
    "it": "it",
    "pt": "pt",
}

# User-Agent required by Wikipedia API policy
_USER_AGENT = "STRADA-Glossary/0.19.0 (business-glossary-lookup)"


def _clean_html(text: str) -> str:
    """Strip HTML tags and decode entities from Wikipedia extracts."""
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    # Collapse multiple whitespace
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _wiki_request(url: str) -> Optional[dict]:
    """Make a GET request to Wikipedia API. Returns parsed JSON or None."""
    req = urllib.request.Request(url, headers={
        "User-Agent": _USER_AGENT,
        "Accept": "application/json",
    })
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return safe_json_field(resp.read().decode("utf-8"), default={}, expect_type=dict)
    except Exception as _e:
        logger.debug("_wiki_request failed for %s: %s", url, _e)
        return None


def search_definitions(
    term: str,
    lang: str = "en",
    limit: int = 5,
) -> List[dict]:
    """
    Search Wikipedia for definitions of a term.

    Returns a list of candidate definitions:
    [
        {
            "title": "ANSI SQL",
            "description": "Short Wikidata description",
            "extract": "Full first-paragraph extract (plain text)",
            "url": "https://en.wikipedia.org/wiki/SQL",
            "source": "Wikipedia (EN)",
        },
        ...
    ]
    """
    wiki_lang = WIKI_LANG_MAP.get(lang, "en")
    encoded_term = urllib.parse.quote(term)

    # Step 1: Search for matching pages
    search_url = (
        f"https://{wiki_lang}.wikipedia.org/w/api.php?"
        f"action=query&list=search&srsearch={encoded_term}"
        f"&srlimit={limit}&format=json&utf8=1"
    )
    search_data = _wiki_request(search_url)
    if not search_data or "query" not in search_data:
        return []

    results = search_data["query"].get("search", [])
    if not results:
        return []

    # Step 2: Get extracts for each result
    page_ids = [str(r["pageid"]) for r in results]
    extracts_url = (
        f"https://{wiki_lang}.wikipedia.org/w/api.php?"
        f"action=query&prop=extracts|info&exintro=1&explaintext=1"
        f"&inprop=url&pageids={'|'.join(page_ids)}"
        f"&format=json&utf8=1"
    )
    extracts_data = _wiki_request(extracts_url)
    if not extracts_data or "query" not in extracts_data:
        return []

    pages = extracts_data["query"].get("pages", {})

    definitions = []
    for r in results:
        page_id = str(r["pageid"])
        page = pages.get(page_id, {})
        extract = page.get("extract", "")
        if not extract or len(extract.strip()) < 20:
            continue

        # Clean and truncate if very long
        extract_clean = extract.strip()
        if len(extract_clean) > 2000:
            # Cut at last sentence boundary within 2000 chars
            cut = extract_clean[:2000]
            last_period = cut.rfind(".")
            if last_period > 500:
                extract_clean = cut[: last_period + 1]
            else:
                extract_clean = cut + "…"

        title = page.get("title", r.get("title", term))
        url = page.get("fullurl", f"https://{wiki_lang}.wikipedia.org/wiki/{urllib.parse.quote(title)}")
        snippet = _clean_html(r.get("snippet", ""))

        definitions.append({
            "title": title,
            "description": snippet,
            "extract": extract_clean,
            "url": url,
            "source": f"Wikipedia ({wiki_lang.upper()})",
        })

    return definitions


def get_page_summary(title: str, lang: str = "en") -> Optional[dict]:
    """
    Get a single page summary via the REST API.
    Useful when the exact page title is known.
    """
    wiki_lang = WIKI_LANG_MAP.get(lang, "en")
    encoded = urllib.parse.quote(title)
    url = f"https://{wiki_lang}.wikipedia.org/api/rest_v1/page/summary/{encoded}"
    data = _wiki_request(url)
    if not data or data.get("type") == "https://mediawiki.org/wiki/HyperSwitch/errors/not_found":
        return None

    extract = data.get("extract", "")
    if not extract or len(extract.strip()) < 20:
        return None

    return {
        "title": data.get("title", title),
        "description": data.get("description", ""),
        "extract": extract.strip(),
        "url": data.get("content_urls", {}).get("desktop", {}).get("page", ""),
        "source": f"Wikipedia ({wiki_lang.upper()})",
    }
