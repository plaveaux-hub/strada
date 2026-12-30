"""
Which source wins when several give the same term:

    DOM (the OWL taxonomy, then the DOM glossary) > STRADA vocabulary (data/anchor_keywords.yaml)
    > the organisation's own glossary terms > imported taxonomies (Common Core...)

Used by the tooltips and by every LLM request that carries glossary terms.
"""
import re
from dataclasses import dataclass, field
from typing import Iterable, Optional

from sqlalchemy.orm import Session

from .domain_service import SYSTEM_DOMAIN, get_project_domains, share_between_domains

DOM, VOCABULARY, OWN, TAXONOMY = range(4)
VOCABULARY_DOMAIN = "STRADA vocabulary"

# What the categories of the YAML file stand for
_CATEGORIES = {
    "bt": "Business Target (BT)", "cc": "Critical Capability (CC)", "bp": "Business Process (BP)", "re": "Realization (RE)",
    "dc_people": "Data Capability (DC), People", "dc_process": "Data Capability (DC), Process",
    "dc_system": "Data Capability (DC), System", "dc_data": "Data Capability (DC), Data",
    "dc_budget": "Data Capability (DC), budget", "dc_roadmap": "Data Capability (DC), roadmap",
}
_IN_BRACKETS = re.compile(r"^(.*\S)\s*\(([^()]+)\)$")


@dataclass
class Entry:
    """A glossary term, with what a source of higher priority says of it."""
    term: object                           # GlossaryTerm
    rank: int
    domain: str
    imposed: Optional[str] = None          # replaces the definition of the term
    prefix: str = ""                       # goes before the definition of the term
    replaced: list = field(default_factory=list)    # the entries this one replaces, highest priority first

    @property
    def token(self) -> str:
        """The text the interface highlights."""
        t = self.term
        return t.abbreviation if t.term_type == "acronym" and t.abbreviation else t.term

    def definition(self, lang: str = "en") -> tuple:
        """(text, language) — the requested language, then English, then any."""
        if self.imposed is not None:
            return self.imposed, "en"
        found = {d.language: d for d in reversed(self.term.definitions)}
        chosen = found.get(lang) or found.get("en") or next(iter(self.term.definitions), None)
        text = (chosen.definition or "") if chosen else ""
        if not text:                       # nothing to give priority to: the next source that defines the term
            lower = next((d for d in (e.definition(lang) for e in self.replaced) if d[0]), None)
            if lower:
                return lower
        return " — ".join(p for p in (self.prefix, text) if p), chosen.language if chosen else ("en" if self.prefix else "")


def _keys(term) -> set:
    """What a term answers to: its label, without its bracketed acronym, and the acronym itself."""
    label = term.term.strip()
    keys = {label}
    m = _IN_BRACKETS.match(label)
    if m:
        keys.add(m.group(1))
        if m.group(2).isupper():
            keys.add(m.group(2))
    if term.term_type == "acronym" and term.abbreviation:
        keys.add(term.abbreviation.strip())
    return {k.lower() for k in keys if k}


def _owl_definitions(db: Session) -> dict:
    from core.models import DOMNode
    out = {}
    for en, fr, definition in db.query(DOMNode.label_en, DOMNode.label_fr, DOMNode.definition_en).order_by(DOMNode.id):
        for label in (en, fr):
            if label and definition:
                out.setdefault(label.strip().lower(), definition)
    return out


def _yaml_meanings() -> dict:
    from core.pipeline.vocab_loader import load_entity_keywords
    out: dict = {}
    for category, languages in load_entity_keywords().items():
        meaning = _CATEGORIES.get(category, category)
        for word in {w for words in languages.values() for w in words}:
            out.setdefault(word.strip().lower(), []).append(meaning)
    return {word: " / ".join(sorted(meanings)) for word, meanings in out.items()}


def _taxonomy_domains(db: Session) -> set:
    from core.models.glossary import GlossaryRelation, GlossaryTerm
    return {d for (d,) in db.query(GlossaryTerm.domain).distinct()
            .join(GlossaryRelation, GlossaryRelation.source_term_id == GlossaryTerm.id)
            .filter(GlossaryRelation.source == "auto_ontology")}


def prioritise(db: Session, terms: Iterable, limit: Optional[int] = None, framework: Optional[dict] = None) -> list:
    """
    Entries of ``terms``, highest priority first, at most ``limit``. A term that a source of higher priority also
    gives is left out, but its definition serves when the other has none. Within a source, the order received is
    kept and only a repeated label is left out.
    ``framework``: {acronym: definition} of the acronyms of STRADA itself, which are DOM.
    """
    owl, yaml, taxonomies, framework = _owl_definitions(db), _yaml_meanings(), _taxonomy_domains(db), framework or {}
    entries = []
    for t in terms:
        keys, domain = _keys(t), t.domain or ""
        official = next((owl[k] for k in sorted(keys, key=len, reverse=True) if k in owl), None)
        meaning = next((yaml[k] for k in sorted(keys, key=len, reverse=True) if k in yaml), None)
        imported = t.term_type == "concept" or t.domain in taxonomies
        entry = Entry(t, TAXONOMY if imported else OWN, domain)
        if domain == SYSTEM_DOMAIN or official:
            entry = Entry(t, DOM, SYSTEM_DOMAIN, imposed=official)
        elif entry.token in framework:
            entry = Entry(t, DOM, SYSTEM_DOMAIN, imposed=framework[entry.token])
        elif meaning and imported:
            entry = Entry(t, VOCABULARY, VOCABULARY_DOMAIN, imposed=meaning)
        elif meaning:                      # the organisation's own words complete the meaning, they do not replace it
            entry = Entry(t, VOCABULARY, domain, prefix=meaning)
        entries.append(entry)

    # at the same rank: the DOM glossary, then the organisation's own words, then the taxonomies
    entries.sort(key=lambda e: (e.rank, e.term.domain != SYSTEM_DOMAIN,
                                e.term.term_type == "concept" or e.term.domain in taxonomies))
    holders: dict = {}
    kept = []
    for e in entries:
        keys = _keys(e.term)
        winner = next((holders[k] for k in keys if k in holders and (
            holders[k].term.domain != e.term.domain or holders[k].term.term.lower() == e.term.term.lower())), None)
        if winner is not None:
            winner.replaced.append(e)
            continue
        for k in keys:
            holders.setdefault(k, e)
        kept.append(e)
    return kept if limit is None else share_between_domains(kept, limit, lambda e: e.term.domain, lambda e: e.rank)


def for_tooltips(entries: list) -> list:
    """[(token, entry)]: one entry for each highlighted text, whatever its case."""
    out: dict = {}
    for e in entries:
        out.setdefault(e.token.lower(), (e.token, e))
    for e in entries:                      # the text of a replaced term leads to the term that replaces it
        for other in e.replaced:
            out.setdefault(other.token.lower(), (other.token, e))
    return list(out.values())


def project_terms(db: Session, project_id: Optional[int]):
    """Query of the glossary terms of the vocabularies active in a project (every vocabulary without a project)."""
    from core.models.glossary import GlossaryTerm
    q = db.query(GlossaryTerm).filter(GlossaryTerm.principal_term_id.is_(None))
    domains = get_project_domains(db, project_id) if project_id else []
    return q.filter(GlossaryTerm.domain.in_(domains)) if domains else q
