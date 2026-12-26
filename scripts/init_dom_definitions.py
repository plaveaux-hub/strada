"""
init_dom_definitions.py
=======================
Initialises missing EN definitions in the DOM Glossary,
following this priority chain:

  1. OWL DOM  — definition extracted directly from dom-v2_1-complete.owl
               (skos:definition or skos:scopeNote or rdfs:comment on the DC node)
               Matching: rdfs:label of the DC node == GlossaryTerm.term (case-insensitive)

  2. DAMA     — Claude AI call with the term + DOM context
               Prompt oriented towards a "DAMA DMBOK definition"

  3. Wikipedia — Claude AI call with the term
               Prompt oriented towards a "Wikipedia / encyclopedic definition"

The script never modifies an already-existing EN definition.
It can be run multiple times safely (idempotent).

Usage
-----
  # Dry-run (print without writing)
  python scripts/init_dom_definitions.py --dry-run

  # Real run, DOM domain
  python scripts/init_dom_definitions.py

  # Other domain / other OWL
  python scripts/init_dom_definitions.py --domain DAMA --owl data/dama.owl

  # Limit sources (1=OWL only, 12=OWL+DAMA, 123=all)
  python scripts/init_dom_definitions.py --sources 123

  # Verbose
  python scripts/init_dom_definitions.py --verbose
"""

import argparse
import logging
import os
import sys
import time

# ── project root on path ────────────────────────────────────────────────────
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import rdflib
from core.database import SessionLocal
from core.models import GlossaryTerm, GlossaryDefinition

log = logging.getLogger("init_dom_definitions")


# ── 1. Build OWL index ──────────────────────────────────────────────────────

def build_owl_index(owl_path: str) -> dict[str, str]:
    """
    Parse the OWL file and return a dict:
        { normalized_label: definition_text_en }

    Priority for definition text on each DC node:
        skos:definition  >  skos:scopeNote  >  rdfs:comment
    Only English literals are kept.
    """
    SKOS = "http://www.w3.org/2004/02/skos/core#"
    RDFS = "http://www.w3.org/2000/01/rdf-schema#"
    DOM  = "http://strategic-advisory.com/ontology/dom/2.0#"

    cap_id_pred  = rdflib.URIRef(DOM  + "capabilityId")
    rdfs_label   = rdflib.URIRef(RDFS + "label")
    skos_def     = rdflib.URIRef(SKOS + "definition")
    skos_scope   = rdflib.URIRef(SKOS + "scopeNote")
    rdfs_comment = rdflib.URIRef(RDFS + "comment")

    g = rdflib.Graph()
    g.parse(owl_path)
    log.info(f"OWL loaded: {len(g)} triples from {owl_path}")

    index: dict[str, str] = {}

    for dc_node, _, _ in g.triples((None, cap_id_pred, None)):
        # Collect all EN labels for this node
        labels_en: list[str] = []
        for o in g.objects(dc_node, rdfs_label):
            lang = getattr(o, "language", None)
            if lang == "en" or lang is None:
                labels_en.append(str(o))

        if not labels_en:
            continue

        # Find best definition
        defn: str | None = None
        for pred in [skos_def, skos_scope, rdfs_comment]:
            for o in g.objects(dc_node, pred):
                lang = getattr(o, "language", None)
                if lang in ("en", None):
                    defn = str(o).strip()
                    break
            if defn:
                break

        if defn:
            for label in labels_en:
                index[label.strip().lower()] = defn

    log.info(f"OWL index built: {len(index)} DC nodes with EN definition")
    return index


# ── 2. AI fallback (DAMA or Wikipedia) ──────────────────────────────────────

def _call_claude(prompt: str, max_tokens: int = 300, db=None) -> str | None:
    """Single LLM call routed through the configured backend. Returns text or None.

    SECURITY: routes via llm_call() -> _get_backend_config() so the call honours
    the admin's backend choice (Ollama local vs Anthropic). Never instantiates the
    Anthropic client directly — glossary terms must not leak to an external API
    when a local backend is configured.
    """
    try:
        from core.pipeline._anthropic import llm_call
        from core.api_helpers import get_api_key
        resp = llm_call(
            payload={
                "max_tokens": max_tokens,
                "messages": [{"role": "user", "content": prompt}],
            },
            api_key=get_api_key(db),
            timeout=30.0,
            db=db,
        )
        content = resp.get("content") or []
        if content and content[0].get("text"):
            return content[0]["text"].strip()
        return None
    except Exception as e:
        log.warning(f"LLM call error: {e}")
        return None


def get_dama_definition(term: str, db=None) -> str | None:
    """
    Ask Claude for a DAMA DMBOK-style definition of the term.
    Returns a concise EN definition or None.
    """
    prompt = (
        f"You are a data management expert. "
        f"Provide a concise, professional definition of the data management term "
        f'"{term}" as it would appear in the DAMA DMBOK or a similar data governance '
        f"reference. "
        f"Reply with the definition only — no preamble, no bullet points, no markdown. "
        f"Maximum 3 sentences."
    )
    result = _call_claude(prompt, db=db)
    if result and len(result) > 20:
        return result
    return None


def get_wikipedia_definition(term: str, db=None) -> str | None:
    """
    Ask Claude for a Wikipedia-style encyclopaedic definition.
    Returns a concise EN definition or None.
    """
    prompt = (
        f"Provide a concise encyclopaedic definition of the term \"{term}\" "
        f"as it would appear on Wikipedia — neutral tone, factual, in English. "
        f"Reply with the definition only — no preamble, no bullet points, no markdown. "
        f"Maximum 3 sentences."
    )
    result = _call_claude(prompt, db=db)
    if result and len(result) > 20:
        return result
    return None


# ── 3. Main initialiser ─────────────────────────────────────────────────────

def init_dom_definitions(
    *,
    domain: str = "DOM",
    owl_path: str | None = None,
    sources: str = "123",       # "1"=OWL, "12"=OWL+DAMA, "123"=all
    dry_run: bool = False,
    verbose: bool = False,
    ai_delay: float = 0.5,      # seconds between AI calls to avoid rate-limit
) -> dict:
    """
    Main entry point. Returns a stats dict.
    """
    if verbose:
        logging.basicConfig(level=logging.DEBUG,
                            format="%(levelname)s  %(message)s")
    else:
        logging.basicConfig(level=logging.INFO,
                            format="%(levelname)s  %(message)s")

    # Default OWL path
    if owl_path is None:
        owl_path = os.path.join(ROOT, "data", "dom-v2_1-complete.owl")

    # Build OWL index if source 1 requested
    owl_index: dict[str, str] = {}
    if "1" in sources and os.path.exists(owl_path):
        owl_index = build_owl_index(owl_path)
    elif "1" in sources:
        log.warning(f"OWL file not found: {owl_path} — source 1 skipped")

    db = SessionLocal()
    stats = {
        "total_terms": 0,
        "already_has_definition": 0,
        "filled_from_owl": 0,
        "filled_from_dama": 0,
        "filled_from_wikipedia": 0,
        "still_empty": 0,
        "errors": 0,
    }

    try:
        terms = (
            db.query(GlossaryTerm)
            .filter(GlossaryTerm.domain == domain)
            .order_by(GlossaryTerm.term)
            .all()
        )
        stats["total_terms"] = len(terms)
        log.info(f"Found {len(terms)} terms in domain '{domain}'")

        for term in terms:
            # Check existing EN definition
            existing_en = next(
                (d for d in term.definitions if d.language == "en"), None
            )
            if existing_en:
                stats["already_has_definition"] += 1
                log.debug(f"SKIP (has EN def): {term.term}")
                continue

            defn_text: str | None = None
            source_label: str = ""

            # ── Priority 1: OWL ─────────────────────────────────────────────
            if "1" in sources and not defn_text:
                key = term.term.strip().lower()
                if key in owl_index:
                    defn_text = owl_index[key]
                    source_label = "OWL (DOM)"
                    stats["filled_from_owl"] += 1

            # ── Priority 2: DAMA via AI ──────────────────────────────────────
            if "2" in sources and not defn_text:
                log.debug(f"Calling DAMA AI for: {term.term}")
                defn_text = get_dama_definition(term.term, db=db)
                if defn_text:
                    source_label = "DAMA DMBOK (AI)"
                    stats["filled_from_dama"] += 1
                time.sleep(ai_delay)

            # ── Priority 3: Wikipedia via AI ─────────────────────────────────
            if "3" in sources and not defn_text:
                log.debug(f"Calling Wikipedia AI for: {term.term}")
                defn_text = get_wikipedia_definition(term.term, db=db)
                if defn_text:
                    source_label = "Wikipedia (AI)"
                    stats["filled_from_wikipedia"] += 1
                time.sleep(ai_delay)

            # ── Result ───────────────────────────────────────────────────────
            if defn_text:
                log.info(f"  ✓ [{source_label}] {term.term}")
                if not dry_run:
                    new_def = GlossaryDefinition(
                        term_id=term.id,
                        language="en",
                        definition=defn_text,
                        example=None,
                        source=source_label,
                    )
                    db.add(new_def)
            else:
                stats["still_empty"] += 1
                log.warning(f"  ✗ NO DEFINITION FOUND: {term.term}")

        if not dry_run:
            db.commit()
            log.info("Database committed.")
        else:
            log.info("DRY RUN — no changes written.")

    except Exception as e:
        db.rollback()
        stats["errors"] += 1
        log.error(f"Fatal error: {e}", exc_info=True)
    finally:
        db.close()

    # ── Summary ──────────────────────────────────────────────────────────────
    print("\n" + "─" * 55)
    print(f"  Domain          : {domain}")
    print(f"  OWL             : {owl_path}")
    print(f"  Dry run         : {dry_run}")
    print(f"  Sources         : {'OWL' if '1' in sources else ''}  "
          f"{'DAMA' if '2' in sources else ''}  "
          f"{'Wikipedia' if '3' in sources else ''}")
    print("─" * 55)
    print(f"  Total terms         : {stats['total_terms']}")
    print(f"  Already had EN def  : {stats['already_has_definition']}")
    print(f"  Filled from OWL     : {stats['filled_from_owl']}")
    print(f"  Filled from DAMA    : {stats['filled_from_dama']}")
    print(f"  Filled from Wikipedia: {stats['filled_from_wikipedia']}")
    print(f"  Still empty         : {stats['still_empty']}")
    if stats["errors"]:
        print(f"  Errors              : {stats['errors']}")
    print("─" * 55)

    return stats


# ── CLI ──────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Initialise missing EN definitions in a STRADA glossary domain."
    )
    parser.add_argument(
        "--domain", default="DOM",
        help="Glossary domain to process (default: DOM)"
    )
    parser.add_argument(
        "--owl", default=None, dest="owl_path",
        help="Path to OWL file (default: data/dom-v2_1-complete.owl)"
    )
    parser.add_argument(
        "--sources", default="123",
        help="Priority chain: '1'=OWL only, '12'=OWL+DAMA, '123'=all (default: 123)"
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Preview changes without writing to the database"
    )
    parser.add_argument(
        "--verbose", "-v", action="store_true",
        help="Show DEBUG output"
    )
    parser.add_argument(
        "--ai-delay", type=float, default=0.5,
        help="Seconds between AI calls (default: 0.5)"
    )

    args = parser.parse_args()

    init_dom_definitions(
        domain=args.domain,
        owl_path=args.owl_path,
        sources=args.sources,
        dry_run=args.dry_run,
        verbose=args.verbose,
        ai_delay=args.ai_delay,
    )
