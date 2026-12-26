"""
DOM Glossary Definition Initialiser
====================================

Populates missing English definitions for DOM-domain glossary terms using
a three-tier priority chain:

  Priority 1 — OWL specification text (S1 section if available, otherwise
                skos:definition directly on the capability node)
  Priority 2 — Matching term in the DAMA domain of the same glossary
  Priority 3 — Wikipedia first-paragraph extract (English)

Only terms that are:
  - in domain "DOM"
  - missing an English definition  (or have an empty one)

are processed.  Existing definitions are never overwritten unless
``overwrite=True`` is passed.

Usage (standalone script):
    python -m packages.glossary.services.dom_definition_init_service \\
           --owl data/dom-v2_1-complete.owl \\
           --dry-run

Usage (from application code):
    from packages.glossary.services.dom_definition_init_service import initialise_dom_definitions
    with get_storage().get_session() as db:
        report = initialise_dom_definitions(db, owl_path="data/dom-v2_1-complete.owl")
        print(report)
"""

from __future__ import annotations

import argparse
import logging
import sys
import os
from dataclasses import dataclass, field
from typing import Dict, List, Optional

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------

@dataclass
class TermResult:
    term_id: int
    term: str
    source: str          # "owl_s1" | "owl_skos" | "dama" | "wikipedia" | "not_found"
    definition: str
    dry_run: bool = False


@dataclass
class InitReport:
    total_dom_terms: int = 0
    already_have_def: int = 0
    filled_owl_s1: int = 0
    filled_owl_skos: int = 0
    filled_dama: int = 0
    filled_wikipedia: int = 0
    not_found: int = 0
    errors: List[str] = field(default_factory=list)
    results: List[TermResult] = field(default_factory=list)

    @property
    def filled_total(self) -> int:
        return self.filled_owl_s1 + self.filled_owl_skos + self.filled_dama + self.filled_wikipedia

    def __str__(self) -> str:
        lines = [
            "DOM definition initialisation report",
            f"  Total DOM terms       : {self.total_dom_terms}",
            f"  Already had EN def    : {self.already_have_def}",
            f"  Filled — OWL S1       : {self.filled_owl_s1}",
            f"  Filled — OWL skos:def : {self.filled_owl_skos}",
            f"  Filled — DAMA glossary: {self.filled_dama}",
            f"  Filled — Wikipedia    : {self.filled_wikipedia}",
            f"  Not found             : {self.not_found}",
        ]
        if self.errors:
            lines.append(f"  Errors                : {len(self.errors)}")
            for e in self.errors[:5]:
                lines.append(f"    - {e}")
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# OWL index builder
# ---------------------------------------------------------------------------

def _build_owl_index(owl_path: str) -> Dict[str, str]:
    """
    Parse the OWL file and return a dict mapping normalised term labels to
    the best available definition text.

    Priority inside the OWL:
      1. S1 section textContent (via CapabilitySpecification → SectionContent)
      2. skos:definition directly on the capability node

    The key is the normalised (lowercased, stripped) English prefLabel / rdfs:label.
    """
    try:
        import rdflib
    except ImportError:
        raise RuntimeError("rdflib is required: pip install rdflib")

    if not os.path.exists(owl_path):
        raise FileNotFoundError(f"OWL file not found: {owl_path}")

    log.info("Parsing OWL file: %s", owl_path)
    g = rdflib.Graph()
    g.parse(owl_path)

    DOM  = "http://strategic-advisory.com/ontology/dom/2.0#"
    SKOS = "http://www.w3.org/2004/02/skos/core#"
    RDFS = "http://www.w3.org/2000/01/rdf-schema#"

    cap_id_pred  = rdflib.URIRef(DOM  + "capabilityId")
    skos_def     = rdflib.URIRef(SKOS + "definition")
    rdfs_label   = rdflib.URIRef(RDFS + "label")
    pref_label   = rdflib.URIRef(SKOS + "prefLabel")
    has_spec     = rdflib.URIRef(DOM  + "hasSpecification")
    has_content  = rdflib.URIRef(DOM  + "hasSectionContent")
    text_content = rdflib.URIRef(DOM  + "textContent")
    for_sect     = rdflib.URIRef(DOM  + "forSection")
    section_num  = rdflib.URIRef(DOM  + "sectionNumber")

    index: Dict[str, str] = {}  # normalised_label → definition_text

    def _get_label(node) -> Optional[str]:
        """Return the best English label for a node."""
        for pred in (pref_label, rdfs_label):
            for val in g.objects(node, pred):
                if not hasattr(val, "language") or val.language in (None, "en", ""):
                    return str(val).strip()
        return None

    def _get_s1_text(cap_node) -> Optional[str]:
        """Walk cap → spec → sectionContent[S1] → textContent."""
        for spec in g.objects(cap_node, has_spec):
            for sc in g.objects(spec, has_content):
                for sect in g.objects(sc, for_sect):
                    snum = list(g.objects(sect, section_num))
                    if snum and str(snum[0]) == "1":
                        tc = list(g.objects(sc, text_content))
                        if tc:
                            return str(tc[0]).strip()
        return None

    # Iterate over all L3 capability nodes (those with a capabilityId)
    for cap, _, _ in g.triples((None, cap_id_pred, None)):
        label = _get_label(cap)
        if not label:
            continue

        # Priority 1: S1 section text
        definition = _get_s1_text(cap)
        if not definition:
            # Priority 2: skos:definition on the node itself
            defs = list(g.objects(cap, skos_def))
            if defs:
                definition = str(defs[0]).strip()

        if definition:
            index[label.lower()] = definition
            # Also index common variations (without hyphens/brackets)
            alt = label.lower().replace("-", " ").replace("&", "and")
            if alt != label.lower():
                index[alt] = definition

    log.info("OWL index built: %d entries", len(index))
    return index


# ---------------------------------------------------------------------------
# DAMA index builder
# ---------------------------------------------------------------------------

def _build_dama_index(db) -> Dict[str, str]:
    """
    Return a dict mapping normalised DAMA term labels to their EN definitions.
    Also indexes alt-labels (synonyms).
    """
    from core.models import GlossaryTerm

    index: Dict[str, str] = {}
    dama_terms = (
        db.query(GlossaryTerm)
        .filter(GlossaryTerm.domain == "DAMA")
        .all()
    )
    for t in dama_terms:
        en_def = next(
            (d.definition for d in t.definitions if d.language == "en" and d.definition),
            None
        )
        if en_def:
            index[t.term.lower().strip()] = en_def
            # Index abbreviation too
            if t.abbreviation:
                index[t.abbreviation.lower().strip()] = en_def

    log.info("DAMA index built: %d entries", len(index))
    return index


# ---------------------------------------------------------------------------
# Wikipedia lookup (thin wrapper around existing service)
# ---------------------------------------------------------------------------

def _lookup_wikipedia(term: str) -> Optional[str]:
    """
    Return a plain-text English definition from Wikipedia, or None.
    Uses the existing wikipedia_service.  Returns only the first sentence
    of the extract to keep definitions concise.
    """
    try:
        from packages.glossary.services.wikipedia_service import (
            get_page_summary,
            search_definitions,
        )
    except ImportError:
        log.warning("wikipedia_service not available — skipping Wikipedia fallback")
        return None

    # Try exact title first (faster)
    result = get_page_summary(term, lang="en")
    if not result:
        # Fallback to search
        candidates = search_definitions(term, lang="en", limit=3)
        if candidates:
            result = candidates[0]

    if not result:
        return None

    extract: str = result.get("extract", "")
    if not extract or len(extract) < 20:
        return None

    # Keep first two sentences to stay concise
    sentences = extract.split(". ")
    short = ". ".join(sentences[:2]).strip()
    if not short.endswith("."):
        short += "."

    # Append source attribution
    url = result.get("url", "")
    if url:
        short += f"  (Source: {url})"

    return short


# ---------------------------------------------------------------------------
# Main service function
# ---------------------------------------------------------------------------

def initialise_dom_definitions(
    db,
    *,
    owl_path: str = None,
    tenant_id: str = "default",
    overwrite: bool = False,
    skip_wikipedia: bool = False,
    dry_run: bool = False,
    created_by: int = 1,
) -> InitReport:
    """
    Populate missing English definitions for DOM-domain glossary terms.

    Parameters
    ----------
    db          : SQLAlchemy Session
    owl_path    : Path to the DOM OWL file (default: resolved from StradaConfig)
    tenant_id   : Tenant scope (default: "default")
    overwrite   : If True, overwrite existing EN definitions too
    skip_wikipedia : If True, skip the Wikipedia fallback (faster, offline-safe)
    dry_run     : If True, compute but do not persist anything
    created_by  : User ID to record as creator of new definitions

    Returns
    -------
    InitReport  : Summary of what was done (or would be done in dry_run mode)
    """
    from core.models import GlossaryTerm, GlossaryDefinition
    from packages.core.config.settings import get_config

    if owl_path is None:
        owl_path = get_config().owl_path

    report = InitReport()

    # ── Build lookup indexes ──────────────────────────────────────────────
    try:
        owl_index = _build_owl_index(owl_path)
    except Exception as exc:
        report.errors.append(f"OWL index failed: {exc}")
        owl_index = {}

    dama_index = _build_dama_index(db)

    # ── Fetch all DOM terms for this tenant ───────────────────────────────
    dom_terms = (
        db.query(GlossaryTerm)
        .filter(
            GlossaryTerm.domain == "DOM",
            GlossaryTerm.tenant_id == tenant_id,
        )
        .all()
    )
    report.total_dom_terms = len(dom_terms)
    log.info("Processing %d DOM terms", len(dom_terms))

    for term in dom_terms:
        # Check existing EN definition
        existing_def = next(
            (d for d in term.definitions if d.language == "en"),
            None
        )
        has_content = existing_def and existing_def.definition and existing_def.definition.strip()

        if has_content and not overwrite:
            report.already_have_def += 1
            continue

        # ── Priority 1 & 2: OWL ──────────────────────────────────────────
        key = term.term.lower().strip()
        owl_text = owl_index.get(key)

        # Determine OWL source type for reporting
        if owl_text:
            # If S1 is longer it came from spec textContent; skos:def tends to be shorter
            # We track both as "owl" but distinguish if the OWL index was built with S1
            source = "owl_s1" if len(owl_text) > 200 else "owl_skos"
        else:
            # Try partial match (term name normalised)
            alt_key = key.replace("-", " ").replace("&", "and")
            owl_text = owl_index.get(alt_key)
            if owl_text:
                source = "owl_s1" if len(owl_text) > 200 else "owl_skos"

        definition = owl_text
        source_tag = source if owl_text else None

        # ── Priority 3: DAMA ─────────────────────────────────────────────
        if not definition:
            dama_text = dama_index.get(key)
            if not dama_text:
                # Try abbreviation
                if term.abbreviation:
                    dama_text = dama_index.get(term.abbreviation.lower().strip())
            if dama_text:
                definition = dama_text
                source_tag = "dama"

        # ── Priority 4: Wikipedia ─────────────────────────────────────────
        if not definition and not skip_wikipedia:
            log.debug("Wikipedia lookup for: %s", term.term)
            wiki_text = _lookup_wikipedia(term.term)
            if wiki_text:
                definition = wiki_text
                source_tag = "wikipedia"

        # ── Record result ─────────────────────────────────────────────────
        if not definition:
            report.not_found += 1
            report.results.append(TermResult(
                term_id=term.id,
                term=term.term,
                source="not_found",
                definition="",
                dry_run=dry_run,
            ))
            log.debug("No definition found for DOM term: %s", term.term)
            continue

        # Persist (unless dry_run)
        if not dry_run:
            if existing_def:
                existing_def.definition = definition
                existing_def.source = f"init:{source_tag}"
            else:
                new_def = GlossaryDefinition(
                    term_id=term.id,
                    language="en",
                    definition=definition,
                    source=f"init:{source_tag}",
                )
                db.add(new_def)

        # Update counters
        if source_tag == "owl_s1":
            report.filled_owl_s1 += 1
        elif source_tag == "owl_skos":
            report.filled_owl_skos += 1
        elif source_tag == "dama":
            report.filled_dama += 1
        elif source_tag == "wikipedia":
            report.filled_wikipedia += 1

        report.results.append(TermResult(
            term_id=term.id,
            term=term.term,
            source=source_tag,
            definition=definition,
            dry_run=dry_run,
        ))

    if not dry_run:
        try:
            db.commit()
            log.info("Committed %d new EN definitions", report.filled_total)
        except Exception as exc:
            db.rollback()
            report.errors.append(f"Commit failed: {exc}")
            log.error("Commit failed: %s", exc)

    return report


# ---------------------------------------------------------------------------
# REST API endpoint helper (called from glossary v1.py)
# ---------------------------------------------------------------------------

def run_init_for_project(
    db,
    *,
    project_id: int,
    owl_path: str = None,
    overwrite: bool = False,
    skip_wikipedia: bool = False,
    dry_run: bool = False,
    current_user_id: int = 1,
    tenant_id: str = "default",
) -> dict:
    """
    Wrapper for calling from a FastAPI route.  Returns a JSON-serialisable dict.
    """
    report = initialise_dom_definitions(
        db,
        owl_path=owl_path,
        tenant_id=tenant_id,
        overwrite=overwrite,
        skip_wikipedia=skip_wikipedia,
        dry_run=dry_run,
        created_by=current_user_id,
    )
    return {
        "dry_run": dry_run,
        "total_dom_terms": report.total_dom_terms,
        "already_have_definition": report.already_have_def,
        "filled": {
            "owl_s1": report.filled_owl_s1,
            "owl_skos": report.filled_owl_skos,
            "dama": report.filled_dama,
            "wikipedia": report.filled_wikipedia,
            "total": report.filled_total,
        },
        "not_found": report.not_found,
        "errors": report.errors,
        "details": [
            {
                "term_id": r.term_id,
                "term": r.term,
                "source": r.source,
                "definition_preview": r.definition[:120] + "…" if len(r.definition) > 120 else r.definition,
            }
            for r in report.results
        ],
    }


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

def _cli() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(levelname)s  %(message)s",
    )

    parser = argparse.ArgumentParser(
        description="Initialise EN definitions for DOM glossary terms."
    )
    parser.add_argument(
        "--owl",
        default="data/dom-v2_1-complete.owl",
        help="Path to the DOM OWL file (default: data/dom-v2_1-complete.owl)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be done without writing to the database",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Overwrite existing EN definitions",
    )
    parser.add_argument(
        "--skip-wikipedia",
        action="store_true",
        help="Skip the Wikipedia fallback (offline / faster)",
    )
    parser.add_argument(
        "--tenant",
        default="default",
        help="Tenant ID (default: default)",
    )
    args = parser.parse_args()

    # Bootstrap path so the module can import core/packages
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__)
    ))))
    if root not in sys.path:
        sys.path.insert(0, root)

    from core.database import SessionLocal

    db = SessionLocal()
    try:
        report = initialise_dom_definitions(
            db,
            owl_path=args.owl,
            tenant_id=args.tenant,
            overwrite=args.overwrite,
            skip_wikipedia=args.skip_wikipedia,
            dry_run=args.dry_run,
        )
    finally:
        db.close()

    print()
    print(report)
    print()

    if args.dry_run:
        print("DRY RUN — no changes written to the database.")
    else:
        print(f"Done. {report.filled_total} definitions written.")

    # Detailed output
    not_found = [r for r in report.results if r.source == "not_found"]
    if not_found:
        print(f"\nTerms with no definition found ({len(not_found)}):")
        for r in not_found:
            print(f"  - {r.term} (id={r.term_id})")


if __name__ == "__main__":
    _cli()
