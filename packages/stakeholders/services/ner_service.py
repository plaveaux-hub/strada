"""
Named-entity recognition for the Data Citizenship discovery.

Finds the people, teams and functions a passage names, with their character offsets (each
discovered stakeholder stays traceable to its passage — AI principle P2). Three backends,
tried in this order and combined:

  1. GLiNER (zero-shot, multilingual)   — labels chosen by STRADA: person, team, job title.
  2. spaCy  (per-language model)        — PER / ORG entities.
  3. Patterns (always on, no model)     — civilities, initials, NOM Prénom, particles,
                                          e-mail addresses, function phrases without a name.

The patterns are a recall safety net, not a filter: a passage is sent to the LLM when ANY backend
finds a mention. The models are loaded from the local cache only (on-premise: no download at run
time); ``scripts/download_ner_models.py`` installs them once. A missing model or library simply
leaves that backend out — the discovery never fails because of NER.

Settings (environment):
  STRADA_NER_BACKENDS  comma list among gliner,spacy,patterns   (default: all three)
  STRADA_NER_MODEL     GLiNER model id                          (default: urchade/gliner_multi-v2.1)
  STRADA_NER_THRESHOLD GLiNER score threshold                   (default: 0.45)
"""

from __future__ import annotations

import logging
import os
import re
import threading
from dataclasses import dataclass, asdict
from functools import lru_cache

logger = logging.getLogger("strada.ner")

GLINER_LABELS = {"person": "person", "team or department": "team", "job title": "function"}
INTERFACE_LANGUAGES = ("fr", "en", "nl", "de", "es", "it", "pt")
SPACY_MODELS = {
    "fr": ("fr_core_news_lg", "fr_core_news_md", "fr_core_news_sm"),
    "en": ("en_core_web_lg", "en_core_web_md", "en_core_web_sm"),
    "es": ("es_core_news_lg", "es_core_news_md", "es_core_news_sm"),
    "de": ("de_core_news_lg", "de_core_news_md", "de_core_news_sm"),
    "nl": ("nl_core_news_lg", "nl_core_news_md", "nl_core_news_sm"),
    "it": ("it_core_news_lg", "it_core_news_md", "it_core_news_sm"),
    "pt": ("pt_core_news_lg", "pt_core_news_md", "pt_core_news_sm"),
    "xx": ("xx_ent_wiki_sm",),
}


@dataclass(frozen=True)
class Mention:
    text: str
    kind: str          # person | team | function | email
    start: int
    end: int
    source: str        # gliner | spacy | pattern

    def as_dict(self) -> dict:
        return asdict(self)


def backends() -> list[str]:
    raw = os.environ.get("STRADA_NER_BACKENDS", "gliner,spacy,patterns")
    return [b.strip().lower() for b in raw.split(",") if b.strip()]


# ── Patterns (no model) ──────────────────────────────────────────────────────

_UP = r"A-ZÀ-ÖØ-ÞĀ-Ž"
_LO = r"a-zà-öø-ÿā-ž"
_CAP = (rf"(?:Ma?c[{_UP}][{_LO}]+|[{_UP}](?:['’][{_UP}])?[{_LO}]+)"   # Laurent, O'Neill, McDonald, MacLeod
        rf"(?:['’\-](?:Ma?c)?[{_UP}]?[{_LO}]+)*")                         # García-López, Mary-Ann
_ALLCAPS = rf"[{_UP}]{{2,}}(?:['’\-][{_UP}]{{2,}})*"            # BEKKERS, GARCIA-LOPEZ
# Name particles of the seven interface languages (fr, en, nl, de, es, it, pt) and common others
_PART = (r"(?:de|du|des|de la|d'|del|de los|de las|della|degli|dei|di|da|das|do|dos|e|y|"
         r"van|van der|van den|van de|von|von der|zu|zur|der|den|ten|ter|te|"
         r"le|la|lo|ben|bin|al|el|mac|mc)")
_INIT = rf"[{_UP}]\.(?:\s?-?[{_UP}]\.)*"                         # L. / J.-B. / J. B.
# Civilities and titles: fr, en, nl, de, es, it, pt
_CIV = (r"(?:M\.|MM\.|Mme|Mmes|Mlle|Me|Pr\.?|Mr\.?|Mrs\.?|Ms\.?|Dr\.?|Dr\.ª|Dra\.?|Prof\.?|"
        r"Dhr\.?|Mevr\.?|Mw\.?|Ir\.|Ing\.?|Drs\.|"
        r"Herr|Frau|Hr\.|Fr\.|Dipl\.-Ing\.|"
        r"Sr\.?|Sra\.?|Srta\.?|D\.|Dña\.?|Don|Doña|Lic\.|"
        r"Sig\.?|Sig\.ra|Sig\.na|Dott\.?|Dott\.ssa|Avv\.|Geom\.|"
        r"Eng\.?|Engª|Exmo\.?|Exma\.?)")
_SURNAME = rf"(?:{_PART}\s+)?(?:{_CAP}|{_ALLCAPS})"
# Given name(s) + surname(s): Laurent Bekkers, José Luis Rodríguez Zapatero, João Pedro dos Santos,
# Jean-Pierre de La Tour d'Auvergne, Pieter van der Berg
_FULL = (rf"{_CAP}(?:\s+{_CAP})?\s+(?:{_PART}\s+)*{_SURNAME}"
         rf"(?:\s+(?:{_PART}\s+)?{_SURNAME}|\s+d['’]{_CAP}){{0,2}}")

PERSON_PATTERNS = [
    re.compile(rf"\b{_FULL}\b"),
    # NOM Prénom                          — BEKKERS Laurent
    re.compile(rf"\b{_ALLCAPS}(?:\s+{_ALLCAPS})?\s+{_CAP}\b"),
    # Initiale(s) + nom / nom + initiale  — L. Bekkers, J.-B. Moreau, DUPONT J.
    re.compile(rf"(?<![\w.]){_INIT}\s?{_SURNAME}(?:\s+{_SURNAME})?\b"),
    re.compile(rf"\b{_ALLCAPS}\s+{_INIT}"),
    # Civilité(s) + nom                   — Mme de La Fontaine, Herr Dr. Klaus von der Heide, Sig.ra Chiara De Luca
    re.compile(rf"(?<!\w){_CIV}(?:\s+{_CIV})*\s+(?:{_FULL}|{_SURNAME})"),
]
EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")
FUNCTION_RE = re.compile(
    r"\b(?:(?:le|la|les|l'|notre|our|the|el|los|las|der|die|den|de|het|il|lo|i|o|a|os|as)\s+)?"
    r"(?:"
    r"directeur|directrice|responsable|chef|cheffe|propriétaire|"                       # fr
    r"head|chief\s+\w+\s+officer|manager|owner|steward|lead|officer|"                  # en
    r"hoofd|eigenaar|verantwoordelijke|leidinggevende|"                                # nl
    r"leiter|leiterin|direktor|direktorin|verantwortliche[rn]?|eigentümer|"           # de
    r"director|directora|jefe|jefa|gerente|propietario|propietaria|"                  # es
    r"direttore|direttrice|responsabile|capo|proprietario|"                           # it
    r"diretora|diretor|chefe|responsável|proprietária|proprietário"                   # pt
    r")\b"
    r"(?:\s+(?:des?|du|de la|of|of the|de los|de las|del|der|des|van|van de|dei|della|degli|da|do|dos|das)"
    r"\s+[\w’'\-]+(?:\s+[\w’'\-]+){0,2})?",
    re.I,
)
# Capitalised word pairs that are never people (sentence starts, months, common headings)
_STOP_FIRST = {
    # articles / determiners — fr, en, nl, de, es, it, pt
    "le", "la", "les", "un", "une", "des", "ce", "cette", "the", "a", "an", "this", "het", "een", "deze", "dit",
    "der", "die", "das", "ein", "eine", "el", "los", "las", "una", "il", "lo", "gli", "o", "os", "as", "um", "uma",
    # months — fr, en, nl, de, es, it, pt
    "janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre", "décembre",
    "january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december",
    "januari", "februari", "maart", "mei", "juni", "juli", "augustus",
    "januar", "februar", "märz", "dezember", "oktober",
    "enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre",
    "gennaio", "febbraio", "aprile", "maggio", "giugno", "luglio", "settembre", "ottobre", "dicembre",
    "janeiro", "fevereiro", "março", "maio", "junho", "julho", "setembro", "outubro", "novembro", "dezembro",
    # headings
    "table", "tableau", "tabel", "tabelle", "tabla", "tabella", "tabela", "figure", "figuur", "abbildung", "figura",
    "annexe", "annex", "bijlage", "anhang", "anexo", "allegato", "section", "chapitre", "chapter", "hoofdstuk", "kapitel",
    "capítulo", "capitolo", "page", "pagina", "seite", "página", "version", "versie", "versión", "versione", "versão",
    "document", "documento", "dokument",
    # capitalised function nouns (German capitalises every noun)
    "leiter", "leiterin", "direktor", "direktorin", "geschäftsführer", "geschäftsführerin", "abteilung", "bereich",
    "director", "directeur", "direttore", "diretor", "head", "chief",
}


# Capitalised title words that may follow a name ("Laurent Bekkers Directeur Général") — trimmed
_TITLE_TAIL = {
    "directeur", "directrice", "général", "générale", "adjoint", "adjointe", "président", "présidente", "responsable",
    "director", "manager", "head", "chief", "officer", "president", "vice", "general", "senior", "junior", "lead",
    "directeur-generaal", "hoofd", "voorzitter", "leiter", "leiterin", "direktor", "direktorin", "vorstand",
    "geschäftsführer", "directora", "jefe", "jefa", "presidente", "gerente", "direttore", "direttrice",
    "diretor", "diretora", "chefe", "ceo", "cfo", "coo", "cio", "cdo", "cto", "dsi", "daf", "drh", "pdg", "rssi",
}


def _trim(text: str, start: int, end: int) -> tuple[str, int]:
    words = text[start:end].split()
    while len(words) > 2 and words[-1].lower().strip(".,;:") in _TITLE_TAIL:
        words.pop()
    kept = " ".join(words)
    return kept, start + len(kept)


def _pattern_mentions(text: str) -> list[Mention]:
    out = []
    for rx in PERSON_PATTERNS:
        for m in rx.finditer(text):
            first = m.group(0).split()[0].lower().strip(".")
            if first in _STOP_FIRST:
                continue
            name, end = _trim(text, m.start(), m.end())
            out.append(Mention(name.strip(), "person", m.start(), end, "pattern"))
    for m in EMAIL_RE.finditer(text):
        out.append(Mention(m.group(0), "email", m.start(), m.end(), "pattern"))
    for m in FUNCTION_RE.finditer(text):
        if len(m.group(0)) > 6:
            out.append(Mention(m.group(0).strip(), "function", m.start(), m.end(), "pattern"))
    return out


# ── GLiNER ───────────────────────────────────────────────────────────────────

_load_lock = threading.Lock()


@lru_cache(maxsize=1)
def _gliner():
    try:
        from gliner import GLiNER
    except ImportError:
        logger.info("NER: gliner not installed — backend skipped")
        return None
    name = os.environ.get("STRADA_NER_MODEL", "urchade/gliner_multi-v2.1")
    try:
        with _load_lock:
            model = GLiNER.from_pretrained(name, local_files_only=True)
        logger.info("NER: GLiNER model %s loaded", name)
        return model
    except Exception as exc:
        logger.warning("NER: GLiNER model %s not available locally (%s) — run scripts/download_ner_models.py", name, exc)
        return None


def _gliner_mentions(text: str) -> list[Mention]:
    model = _gliner()
    if model is None:
        return []
    thr = float(os.environ.get("STRADA_NER_THRESHOLD", "0.45"))
    out = []
    # GLiNER works on ~384 tokens: windows of 1 200 characters overlapping by 150
    step, size = 1050, 1200
    for off in range(0, max(len(text), 1), step):
        chunk = text[off:off + size]
        if not chunk.strip():
            continue
        try:
            for e in model.predict_entities(chunk, list(GLINER_LABELS), threshold=thr):
                out.append(Mention(e["text"].strip(), GLINER_LABELS[e["label"]], off + e["start"], off + e["end"], "gliner"))
        except Exception as exc:
            logger.warning("NER: GLiNER failed on a chunk: %s", exc)
            break
        if off + size >= len(text):
            break
    return out


# ── spaCy ────────────────────────────────────────────────────────────────────

@lru_cache(maxsize=16)
def _spacy(lang: str):
    try:
        import spacy
    except ImportError:
        return None
    for name in SPACY_MODELS.get(lang, ()) + SPACY_MODELS["xx"]:
        try:
            return spacy.load(name, disable=["parser", "lemmatizer", "tagger", "morphologizer", "attribute_ruler"])
        except Exception:
            continue
    logger.info("NER: no spaCy model installed for '%s' — backend skipped", lang)
    return None


def _spacy_mentions(text: str, lang: str) -> list[Mention]:
    nlp = _spacy(lang)
    if nlp is None:
        return []
    kinds = {"PER": "person", "PERSON": "person", "ORG": "team"}
    return [Mention(e.text.strip(), kinds[e.label_], e.start_char, e.end_char, "spacy")
            for e in nlp(text[:100_000]).ents if e.label_ in kinds]


# ── Public API ───────────────────────────────────────────────────────────────

def detect_language(text: str) -> str:
    try:
        from core.pipeline.format_service import detect_language as _dl
        return _dl(text).primary or "en"
    except Exception:
        return "en"


def available_backends() -> dict:
    """Which backends would actually run (for the UI and the logs)."""
    b = backends()
    return {"gliner": "gliner" in b and _gliner() is not None,
            "spacy": "spacy" in b and any(_spacy(l) is not None for l in INTERFACE_LANGUAGES),
            "patterns": "patterns" in b}


def detect_mentions(text: str, lang: str | None = None) -> list[Mention]:
    """People, teams, functions and e-mail addresses named in ``text`` (overlaps resolved)."""
    if not text or not text.strip():
        return []
    b = backends()
    found: list[Mention] = []
    if "gliner" in b:
        found += _gliner_mentions(text)
    if "spacy" in b:
        found += _spacy_mentions(text, lang or detect_language(text))
    if "patterns" in b:
        found += _pattern_mentions(text)
    return _resolve_overlaps(found)


_RANK = {"gliner": 0, "spacy": 1, "pattern": 2}


def _resolve_overlaps(mentions: list[Mention]) -> list[Mention]:
    """One mention per span within each family: people/teams on one side, functions and e-mail
    addresses on the other (a function phrase may overlap a name: both are kept). Within a family:
    model over pattern, longer over shorter, person over team."""
    def _one_family(items: list[Mention]) -> list[Mention]:
        order = sorted(items, key=lambda m: (m.start, -(m.end - m.start), _RANK[m.source]))
        kept: list[Mention] = []
        for m in order:
            clash = next((k for k in kept if m.start < k.end and k.start < m.end), None)
            if clash is None:
                kept.append(m)
            elif m.kind == "person" and clash.kind == "team" and (m.end - m.start) >= (clash.end - clash.start):
                kept[kept.index(clash)] = m
        return kept
    names = _one_family([m for m in mentions if m.kind in ("person", "team")])
    others = _one_family([m for m in mentions if m.kind not in ("person", "team")])
    return sorted(names + others, key=lambda m: m.start)
