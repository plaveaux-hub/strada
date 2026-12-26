"""
format_service — Phase 0: Format detection, language detection,
and adaptive segmentation parameter generation.

Introduced in v0.44 (SPEC-semantic-segmentation §2).

Optional dependencies (graceful fallback if not installed):
    langdetect   — pip install langdetect
    python-magic — pip install python-magic
"""

import re
import logging
import zipfile
from dataclasses import dataclass

logger = logging.getLogger("strada.inference")


# ── Public data classes ───────────────────────────────────────────────────────

@dataclass
class FormatInfo:
    format: str            # "pdf"|"docx"|"xlsx"|"pptx"|"eml"|"msg"|"txt"|"md"|"csv"
    mime_type: str
    is_email: bool
    is_email_chain: bool   # True if In-Reply-To or multiple From headers found
    has_attachments: bool
    confidence: float      # 0.0–1.0


@dataclass
class LanguageInfo:
    primary: str           # ISO 639-1: "fr"|"de"|"nl"|"it"|"es"|"en"
    secondary: list        # other languages detected (mixed doc)
    is_mixed: bool         # True if >1 language with confidence >0.3
    script: str            # "latin"|"cyrillic"|"arabic"|"other"
    confidence: float


@dataclass
class SegmentationParams:
    min_length: int
    max_length: int
    heading_patterns: list          # list[re.Pattern]
    merge_threshold: float          # OU similarity threshold (0.0–1.0)
    context_window: int             # chars of preceding passage → context_before
    strategy: str                   # "standard"|"email"|"email_chain"|"spreadsheet"|"pptx"


# ── Multilingual heading patterns (spec §2.5) ─────────────────────────────────

_HEADING_PATTERNS_RAW = [
    # Numbered (universal)
    r"^\d+[\.]\s+\S.{3,}",                                    # "1. Introduction"
    r"^\d+\.\d+[\.|\s]+\S.{2,}",                              # "3.2 Gouvernance des données"
    r"^[A-Z]\.\s+\S.{3,}",                                    # "A. Périmètre"
    # Markdown
    r"^#{1,4}\s+\S.{2,}",                                     # "## Section"
    # ALL CAPS (EN/NL/DE/FR)
    r"^[A-ZÀÂÄÉÈÊËÎÏÔÙÛÜŸÆŒ][A-ZÀÂÄÉÈÊËÎÏÔÙÛÜŸÆŒ\s&:,\-]{5,}$",
    # Title-case short line (all styles)
    r"^[A-ZÀÂÄÉÈÊËÎÏÔÙÛÜŸÆŒ\u00C0-\u00FF][^\n.!?]{3,59}[^.!?\s]\s*$",
    # German Großschreibung
    r"^[A-ZÄÖÜ][a-zäöüß]+(?:\s+[A-ZÄÖÜ][a-zäöüß]+){0,4}:?\s*$",
    # Email headers (email/email_chain strategy)
    r"^(?:De|From|An|To|Aan|À|Da|Von|Sujet|Subject|Object|Date)\s*:",
    r"^-{3,}\s*(?:Message|Email|Original|Forwarded)",
]

HEADING_PATTERNS = [re.compile(p, re.MULTILINE) for p in _HEADING_PATTERNS_RAW]


# ── Segmentation defaults per document_type (spec §2.4) ──────────────────────

_DOC_TYPE_DEFAULTS = {
    "strategic_document": dict(min_length=150, max_length=1500, merge_threshold=0.65, strategy="standard"),
    "report":             dict(min_length=120, max_length=1200, merge_threshold=0.60, strategy="standard"),
    "meeting_minutes":    dict(min_length=80,  max_length=800,  merge_threshold=0.70, strategy="standard"),
    "email":              dict(min_length=60,  max_length=600,  merge_threshold=0.80, strategy="email"),
    "email_chain":        dict(min_length=60,  max_length=600,  merge_threshold=0.80, strategy="email_chain"),
    "spreadsheet":        dict(min_length=100, max_length=1000, merge_threshold=0.50, strategy="spreadsheet"),
    "presentation":       dict(min_length=50,  max_length=800,  merge_threshold=0.75, strategy="pptx"),
    "other":              dict(min_length=80,  max_length=1500, merge_threshold=0.60, strategy="standard"),
}


# ── Extension map ─────────────────────────────────────────────────────────────

_EXT_TO_FMT = {
    "pdf":  ("pdf",  "application/pdf"),
    "docx": ("docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
    "doc":  ("docx", "application/msword"),
    "xlsx": ("xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    "xls":  ("xlsx", "application/vnd.ms-excel"),
    "pptx": ("pptx", "application/vnd.openxmlformats-officedocument.presentationml.presentation"),
    "ppt":  ("pptx", "application/vnd.ms-powerpoint"),
    "csv":  ("csv",  "text/csv"),
    "txt":  ("txt",  "text/plain"),
    "md":   ("md",   "text/markdown"),
    "eml":  ("eml",  "message/rfc822"),
    "msg":  ("msg",  "application/vnd.ms-outlook"),
}

_ZIP_CONTENT_HINTS = [
    ("word/",  "docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
    ("xl/",    "xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    ("ppt/",   "pptx", "application/vnd.openxmlformats-officedocument.presentationml.presentation"),
]


# ── Public API ────────────────────────────────────────────────────────────────

def detect_format(filepath: str, declared_extension: str = "") -> FormatInfo:
    """
    Detect the real format of a file by magic bytes + extension.
    Never raises — falls back to extension-based detection on any I/O error.
    """
    fmt, mime, confidence = _from_extension(declared_extension)
    is_email = is_email_chain = has_attachments = False

    try:
        with open(filepath, "rb") as f:
            header = f.read(512)

        if header[:4] == b"%PDF":
            fmt, mime, confidence = "pdf", "application/pdf", 0.99

        elif header[:4] == b"PK\x03\x04":
            fmt, mime = _detect_ooxml_subtype(filepath, declared_extension)
            confidence = 0.95

        elif header[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
            ext = declared_extension.lower().lstrip(".")
            if ext == "msg":
                fmt, mime = "msg", "application/vnd.ms-outlook"
            elif ext == "xls":
                fmt, mime = "xlsx", "application/vnd.ms-excel"
            else:
                fmt, mime = "docx", "application/msword"
            confidence = 0.90

        elif _header_looks_like_eml(header):
            fmt, mime, confidence = "eml", "message/rfc822", 0.92

    except (OSError, IOError) as e:
        logger.debug("detect_format: cannot read %s: %s", filepath, e)

    if fmt in ("eml", "msg"):
        is_email = True
        try:
            is_email_chain, has_attachments = _probe_eml_structure(filepath)
        except Exception as _exc:  # noqa: silent — intentional fallback
            logging.getLogger(__name__).debug("ignored: %s", _exc)
    return FormatInfo(
        format=fmt,
        mime_type=mime,
        is_email=is_email,
        is_email_chain=is_email_chain,
        has_attachments=has_attachments,
        confidence=confidence,
    )


def detect_language(text_sample: str, max_chars: int = 2000) -> LanguageInfo:
    """
    Detect primary language(s) in a text sample.
    Uses langdetect (offline) with word-frequency heuristic fallback.
    """
    sample = text_sample[:max_chars].strip()
    if not sample:
        return LanguageInfo(primary="en", secondary=[], is_mixed=False,
                            script="latin", confidence=0.0)

    try:
        from langdetect import detect_langs  # type: ignore
        results = detect_langs(sample)
        if results:
            primary = results[0].lang
            conf = round(results[0].prob, 2)
            secondary = [r.lang for r in results[1:] if r.prob > 0.3]
            return LanguageInfo(
                primary=primary,
                secondary=secondary,
                is_mixed=bool(secondary),
                script=_lang_to_script(primary),
                confidence=conf,
            )
    except ImportError:
        pass
    except Exception as e:
        logger.debug("langdetect error: %s", e)

    # Heuristic fallback
    words = set(re.findall(r"\b[a-zàáâãäåçèéêëìíîïñòóôõöùúûüýÿæœß]{2,}\b", sample.lower()))
    # The seven interface languages. Each set mixes frequent words with words specific to the
    # language, so that fr / es / it / pt (which share "la", "de", "que"…) are told apart.
    _HINTS = {
        "fr": {"le","la","les","de","du","des","et","en","un","une","est","que","qui","dans","sur","par","pour",
               "avec","aussi","sont","cette","nous","vous","au","aux","été","être","pas"},
        "de": {"der","die","das","und","in","zu","den","von","mit","ist","für","auf","nicht","auch","dem",
               "ein","eine","wird","sind","werden","bei","oder"},
        "nl": {"de","het","een","van","in","is","dat","op","te","zijn","voor","met","maar","naar","als",
               "wordt","niet","ook","bij","deze","worden","er"},
        "it": {"il","lo","la","le","gli","un","una","di","da","in","che","non","del","della","è","sono",
               "anche","per","con","nella","degli","delle","alla","dal","dalla","dai","dei","nel","sul","ai","alle","questo","questa"},
        "es": {"el","la","los","las","un","una","de","que","en","y","se","del","al","es","por","con",
               "para","pero","también","está","son","más","sus"},
        "pt": {"o","os","as","um","uma","de","do","da","dos","das","em","no","na","que","não","para","com",
               "é","são","também","pelo","pela","ao","nos","está","mais"},
        "en": {"the","a","an","and","in","of","to","is","that","this","for","with","are","was","on",
               "be","by","from","have","has","not"},
    }
    scores = {lang: len(words & hints) for lang, hints in _HINTS.items()}
    best = max(scores, key=scores.get) if scores else "en"
    total = sum(scores.values()) or 1
    conf = round(min(scores.get(best, 0) / total, 1.0), 2)
    secondary = [l for l, s in scores.items() if l != best and s / total > 0.3]

    return LanguageInfo(
        primary=best,
        secondary=secondary,
        is_mixed=bool(secondary),
        script=_lang_to_script(best),
        confidence=conf,
    )


def get_segmentation_params(
    format_info: FormatInfo,
    language_info: LanguageInfo,
    document_type: str,
) -> SegmentationParams:
    """Return adaptive SegmentationParams. Email format overrides document_type."""
    if format_info.is_email:
        key = "email_chain" if format_info.is_email_chain else "email"
    elif format_info.format in ("xlsx", "csv"):
        key = "spreadsheet"
    elif format_info.format in ("pptx", "ppt"):
        key = "presentation"
    else:
        key = document_type if document_type in _DOC_TYPE_DEFAULTS else "other"

    p = _DOC_TYPE_DEFAULTS[key]
    return SegmentationParams(
        min_length=p["min_length"],
        max_length=p["max_length"],
        heading_patterns=HEADING_PATTERNS,
        merge_threshold=p["merge_threshold"],
        context_window=200,
        strategy=p["strategy"],
    )


# ── Private helpers ───────────────────────────────────────────────────────────

def _from_extension(declared_extension: str) -> tuple:
    ext = declared_extension.lower().lstrip(".")
    result = _EXT_TO_FMT.get(ext)
    return (result[0], result[1], 0.70) if result else ("txt", "text/plain", 0.30)


def _detect_ooxml_subtype(filepath: str, declared_extension: str) -> tuple:
    try:
        with zipfile.ZipFile(filepath, "r") as zf:
            names = zf.namelist()
            for prefix, fmt, mime in _ZIP_CONTENT_HINTS:
                if any(n.startswith(prefix) for n in names):
                    return fmt, mime
    except Exception as _e:
        logger.debug("format_service: zip content sniff failed (using extension): %s", _e)
    ext = declared_extension.lower().lstrip(".")
    result = _EXT_TO_FMT.get(ext)
    return (result[0], result[1]) if result else ("txt", "text/plain")


def _header_looks_like_eml(header: bytes) -> bool:
    try:
        text = header.decode("utf-8", errors="replace")
        indicators = ("From:", "To:", "Subject:", "MIME-Version:", "Date:",
                      "Return-Path:", "Message-ID:", "Received:", "Content-Type:")
        return sum(1 for ind in indicators if ind in text) >= 2
    except Exception:
        return False


def _probe_eml_structure(filepath: str) -> tuple:
    is_chain = has_att = False
    try:
        with open(filepath, "r", errors="replace") as f:
            content = f.read(10000)
        if "In-Reply-To:" in content or content.count("\nFrom:") > 1:
            is_chain = True
        if "Content-Disposition: attachment" in content:
            has_att = True
    except Exception as _exc:  # noqa: silent — intentional fallback
        logging.getLogger(__name__).debug("ignored: %s", _exc)
    return is_chain, has_att


def _lang_to_script(lang_code: str) -> str:
    if lang_code in {"fr","de","nl","it","es","en","pt","ro","pl","cs","sv","no","da"}:
        return "latin"
    if lang_code in {"ru","uk","bg","sr","mk"}:
        return "cyrillic"
    if lang_code in {"ar","fa","ur"}:
        return "arabic"
    return "other"
