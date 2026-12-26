"""
Ontology import service — Import OWL/RDF/SKOS ontologies as glossary terms.

Parses external ontologies (OWL, RDF/XML, Turtle, N-Triples) and imports
classes/concepts as GlossaryTerms with definitions, examples, and
hierarchical relations (broader/narrower).

Supported formats:
  - OWL/RDF-XML (.owl, .rdf)
  - Turtle (.ttl)
  - N-Triples (.nt)
  - JSON-LD (.jsonld)

Requires: rdflib (pip install rdflib)

Usage:
  1. inspect_ontology(source)  → stats + preview
  2. import_ontology(db, ...)  → imported terms + relations
"""

import os
import logging
from typing import Dict, Optional, Any
from urllib.parse import urlparse

from sqlalchemy.orm import Session

from ..models import (
    GlossaryTerm, GlossaryDefinition, GlossaryRelation,
)

log = logging.getLogger(__name__)

# ── RDF namespace URIs ──

RDFS_LABEL = "http://www.w3.org/2000/01/rdf-schema#label"
RDFS_COMMENT = "http://www.w3.org/2000/01/rdf-schema#comment"
RDFS_SUBCLASSOF = "http://www.w3.org/2000/01/rdf-schema#subClassOf"
RDF_TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
OWL_CLASS = "http://www.w3.org/2002/07/owl#Class"
OWL_DEPRECATED = "http://www.w3.org/2002/07/owl#deprecated"
SKOS_PREFLABEL = "http://www.w3.org/2004/02/skos/core#prefLabel"
SKOS_ALTLABEL = "http://www.w3.org/2004/02/skos/core#altLabel"
SKOS_DEFINITION = "http://www.w3.org/2004/02/skos/core#definition"
SKOS_EXAMPLE = "http://www.w3.org/2004/02/skos/core#example"
SKOS_BROADER = "http://www.w3.org/2004/02/skos/core#broader"
SKOS_NARROWER = "http://www.w3.org/2004/02/skos/core#narrower"
SKOS_RELATED = "http://www.w3.org/2004/02/skos/core#related"
SKOS_CONCEPT = "http://www.w3.org/2004/02/skos/core#Concept"

# OBO / IAO annotation properties (common in biomedical ontologies)
IAO_DEFINITION = "http://purl.obolibrary.org/obo/IAO_0000115"
IAO_EXAMPLE = "http://purl.obolibrary.org/obo/IAO_0000112"
IAO_EDITOR_LABEL = "http://purl.obolibrary.org/obo/IAO_0000111"
IAO_SYNONYM = "http://purl.obolibrary.org/obo/IAO_0000118"

# Dublin Core
DC_TITLE = "http://purl.org/dc/elements/1.1/title"
DC_DESCRIPTION = "http://purl.org/dc/elements/1.1/description"
DCTERMS_TITLE = "http://purl.org/dc/terms/title"
DCTERMS_DESCRIPTION = "http://purl.org/dc/terms/description"


def _get_rdflib():
    """Lazy import rdflib — not required unless importing ontologies."""
    try:
        import rdflib
        return rdflib
    except ImportError:
        raise ImportError(
            "rdflib is required for ontology import. "
            "Install it with: pip install rdflib"
        )


def _detect_format(source: str) -> str:
    """Detect RDF serialization format from file extension or URL."""
    path = urlparse(source).path if source.startswith("http") else source
    ext = os.path.splitext(path)[1].lower()
    return {
        ".owl": "xml",
        ".rdf": "xml",
        ".xml": "xml",
        ".ttl": "turtle",
        ".nt": "nt",
        ".ntriples": "nt",
        ".jsonld": "json-ld",
        ".json": "json-ld",
    }.get(ext, "xml")


def _get_literal(graph, subject, predicates, lang: str = "en") -> Optional[str]:
    """
    Get the best literal value for a subject from a list of candidate predicates.
    Prefers the requested language, falls back to any language, then no-language.
    """
    rdflib = _get_rdflib()

    for pred_uri in predicates:
        pred = rdflib.URIRef(pred_uri)
        values = list(graph.objects(subject, pred))
        if not values:
            continue

        # Prefer exact language match
        for v in values:
            if hasattr(v, "language") and v.language == lang:
                return str(v).strip()

        # Fallback: English
        if lang != "en":
            for v in values:
                if hasattr(v, "language") and v.language == "en":
                    return str(v).strip()

        # Fallback: any literal
        for v in values:
            s = str(v).strip()
            if s:
                return s

    return None


def _extract_local_name(uri: str) -> str:
    """Extract local name from a URI (after last # or /)."""
    s = str(uri)
    for sep in ("#", "/"):
        if sep in s:
            local = s.rsplit(sep, 1)[-1]
            if local:
                return local
    return s


# ── Inspection ──────────────────────────────────

def inspect_ontology(
    source: str,
    *,
    format: str = None,
    lang: str = "en",
) -> Dict[str, Any]:
    """
    Inspect an ontology file or URL without importing.
    
    Args:
        source: File path or URL to an OWL/RDF/SKOS ontology.
        format: RDF format override (xml, turtle, nt, json-ld). Auto-detected if None.
        lang: Preferred language for labels (default: en).
    
    Returns:
        {
            "source": str,
            "format": str,
            "total_triples": int,
            "total_classes": int,
            "classes_with_labels": int,
            "classes_with_definitions": int,
            "languages": [str],
            "ontology_title": str,
            "ontology_description": str,
            "preview": [{"uri", "label", "definition", "parent_label"}, ...],
        }
    """
    rdflib = _get_rdflib()

    fmt = format or _detect_format(source)
    g = rdflib.Graph()
    g.parse(source, format=fmt)

    RDF = rdflib.RDF
    OWL_CLS = rdflib.URIRef(OWL_CLASS)
    SKOS_CON = rdflib.URIRef(SKOS_CONCEPT)

    # Collect all classes (OWL) and concepts (SKOS)
    owl_classes = set(g.subjects(RDF.type, OWL_CLS))
    skos_concepts = set(g.subjects(RDF.type, SKOS_CON))
    all_entities = owl_classes | skos_concepts

    # Filter to named classes only (skip blank nodes)
    named = [e for e in all_entities if isinstance(e, rdflib.URIRef)]

    # Filter deprecated
    deprecated = set()
    dep_pred = rdflib.URIRef(OWL_DEPRECATED)
    for s, _, o in g.triples((None, dep_pred, None)):
        if str(o).lower() in ("true", "1"):
            deprecated.add(s)
    named = [e for e in named if e not in deprecated]

    # Count labels and definitions
    label_preds = [RDFS_LABEL, SKOS_PREFLABEL, IAO_EDITOR_LABEL, DC_TITLE]
    def_preds = [IAO_DEFINITION, RDFS_COMMENT, SKOS_DEFINITION, DC_DESCRIPTION, DCTERMS_DESCRIPTION]

    with_label = 0
    with_def = 0
    languages = set()

    for entity in named:
        label = _get_literal(g, entity, label_preds, lang)
        if label:
            with_label += 1
        defn = _get_literal(g, entity, def_preds, lang)
        if defn:
            with_def += 1

        # Collect languages
        for pred_uri in label_preds:
            for v in g.objects(entity, rdflib.URIRef(pred_uri)):
                if hasattr(v, "language") and v.language:
                    languages.add(v.language)

    # Ontology metadata
    onto_title = None
    onto_desc = None
    for onto in g.subjects(RDF.type, rdflib.OWL.Ontology):
        onto_title = _get_literal(g, onto, [DCTERMS_TITLE, DC_TITLE, RDFS_LABEL], lang)
        onto_desc = _get_literal(g, onto, [DC_DESCRIPTION, DCTERMS_DESCRIPTION, RDFS_COMMENT], lang)
        break

    # Preview: first 20 classes with labels
    preview = []
    for entity in sorted(named, key=str)[:30]:
        label = _get_literal(g, entity, label_preds, lang)
        if not label:
            label = _extract_local_name(entity)
        defn = _get_literal(g, entity, def_preds, lang)

        # Parent
        parent_label = None
        subclass_pred = rdflib.URIRef(RDFS_SUBCLASSOF)
        broader_pred = rdflib.URIRef(SKOS_BROADER)
        for pred in (subclass_pred, broader_pred):
            for parent in g.objects(entity, pred):
                if isinstance(parent, rdflib.URIRef):
                    parent_label = _get_literal(g, parent, label_preds, lang)
                    if not parent_label:
                        parent_label = _extract_local_name(parent)
                    break
            if parent_label:
                break

        preview.append({
            "uri": str(entity),
            "label": label,
            "definition": (defn[:150] + "…") if defn and len(defn) > 150 else defn,
            "parent_label": parent_label,
        })
        if len(preview) >= 20:
            break

    return {
        "source": source,
        "format": fmt,
        "total_triples": len(g),
        "total_classes": len(named),
        "classes_with_labels": with_label,
        "classes_with_definitions": with_def,
        "languages": sorted(languages),
        "ontology_title": onto_title,
        "ontology_description": onto_desc,
        "preview": preview,
    }


# ── Import ──────────────────────────────────────

def import_ontology(
    db: Session,
    *,
    source: str,
    domain: str,
    tenant_id: str = "default",
    created_by: int,
    format: str = None,
    lang: str = "en",
    include_definitions: bool = True,
    include_relations: bool = True,
    status: str = "draft",
    term_type: str = "concept",
    skip_deprecated: bool = True,
    duplicate_strategy: str = "skip",
    uri_filter: str = None,
) -> Dict[str, Any]:
    """
    Import an ontology into the glossary.
    
    Args:
        source: File path or URL to an OWL/RDF/SKOS ontology.
        domain: Glossary domain to assign (e.g., "OBI", "DCAT", "SKOS").
        tenant_id: Tenant ID for multi-tenancy.
        created_by: User ID of the importer.
        format: RDF format override. Auto-detected if None.
        lang: Preferred language for labels/definitions.
        include_definitions: Import definitions as GlossaryDefinitions.
        include_relations: Import rdfs:subClassOf / skos:broader as relations.
        status: Status for imported terms (default: "draft").
        term_type: Term type (default: "concept").
        skip_deprecated: Skip owl:deprecated=true classes.
        duplicate_strategy: "skip" (ignore existing), "update" (overwrite), "error".
        uri_filter: Only import classes whose URI contains this string
                    (e.g., "obolibrary.org/obo/OBI_" to filter OBI-native classes).
    
    Returns:
        {
            "imported": int,
            "skipped": int,
            "updated": int,
            "relations_created": int,
            "errors": [str],
            "domain": str,
            "ontology_title": str,
        }
    """
    rdflib = _get_rdflib()

    fmt = format or _detect_format(source)
    g = rdflib.Graph()
    g.parse(source, format=fmt)
    log.info(f"Parsed {len(g)} triples from {source}")

    RDF = rdflib.RDF
    OWL_CLS = rdflib.URIRef(OWL_CLASS)
    SKOS_CON = rdflib.URIRef(SKOS_CONCEPT)

    # Collect all named classes/concepts
    owl_classes = set(g.subjects(RDF.type, OWL_CLS))
    skos_concepts = set(g.subjects(RDF.type, SKOS_CON))
    all_entities = owl_classes | skos_concepts
    named = [e for e in all_entities if isinstance(e, rdflib.URIRef)]

    # Filter deprecated
    if skip_deprecated:
        dep_pred = rdflib.URIRef(OWL_DEPRECATED)
        deprecated = set()
        for s, _, o in g.triples((None, dep_pred, None)):
            if str(o).lower() in ("true", "1"):
                deprecated.add(s)
        named = [e for e in named if e not in deprecated]

    # Filter by URI prefix
    if uri_filter:
        named = [e for e in named if uri_filter in str(e)]

    log.info(f"Found {len(named)} named classes to import into domain '{domain}'")

    # Ontology metadata
    onto_title = None
    for onto in g.subjects(RDF.type, rdflib.OWL.Ontology):
        onto_title = _get_literal(g, onto, [DCTERMS_TITLE, DC_TITLE, RDFS_LABEL], lang)
        break

    # Predicate lists
    label_preds = [RDFS_LABEL, SKOS_PREFLABEL, IAO_EDITOR_LABEL, DC_TITLE]
    def_preds = [IAO_DEFINITION, RDFS_COMMENT, SKOS_DEFINITION, DC_DESCRIPTION]
    example_preds = [IAO_EXAMPLE, SKOS_EXAMPLE]
    synonym_preds = [SKOS_ALTLABEL, IAO_SYNONYM]

    # ── Phase 1: Create or update terms ──
    uri_to_term = {}  # URI → GlossaryTerm
    imported = 0
    skipped = 0
    updated = 0
    errors = []

    # Pre-load existing terms in this domain for duplicate detection
    existing_terms = {}
    for t in db.query(GlossaryTerm).filter(
        GlossaryTerm.tenant_id == tenant_id,
        GlossaryTerm.domain == domain,
    ).all():
        existing_terms[t.term.lower()] = t

    for entity in named:
        uri = str(entity)

        # Get label
        label = _get_literal(g, entity, label_preds, lang)
        if not label:
            label = _extract_local_name(entity)
        if not label or len(label.strip()) < 2:
            continue

        label = label.strip()

        # Get abbreviation from local name if different from label
        local_name = _extract_local_name(entity)
        abbreviation = None
        if local_name and local_name != label and len(local_name) <= 20:
            abbreviation = local_name

        # Check duplicate
        existing = existing_terms.get(label.lower())
        if existing:
            if duplicate_strategy == "skip":
                uri_to_term[uri] = existing
                skipped += 1
                # Still fall through to definition restore below (term object = existing)
                term = existing
            elif duplicate_strategy == "error":
                errors.append(f"Duplicate: {label}")
                continue
            elif duplicate_strategy == "update":
                term = existing
                updated += 1
            else:
                uri_to_term[uri] = existing
                skipped += 1
                term = existing
        else:
            # Create new term
            term = GlossaryTerm(
                tenant_id=tenant_id,
                term=label,
                term_type=term_type,
                abbreviation=abbreviation,
                domain=domain,
                status=status,
                owner_id=created_by,
                created_by=created_by,
            )
            db.add(term)
            db.flush()

            existing_terms[label.lower()] = term
            imported += 1

        uri_to_term[uri] = term

        # ── Add/restore definition ──
        if include_definitions:
            defn_text = _get_literal(g, entity, def_preds, lang)
            example_text = _get_literal(g, entity, example_preds, lang)

            if defn_text:
                # Check if definition already exists for this language
                existing_def = None
                for d in term.definitions:
                    if d.language == lang:
                        existing_def = d
                        break

                if existing_def:
                    if duplicate_strategy == "update":
                        existing_def.definition = defn_text
                        if example_text:
                            existing_def.example = example_text
                    # "skip" mode: definition exists → leave it untouched
                else:
                    # Definition missing (never created, or lost) → always restore
                    new_def = GlossaryDefinition(
                        term_id=term.id,
                        language=lang,
                        definition=defn_text,
                        example=example_text,
                        source=onto_title or domain,
                    )
                    db.add(new_def)

    db.flush()
    log.info(f"Terms: {imported} imported, {skipped} skipped, {updated} updated")

    # ── Phase 2: Create hierarchical relations ──
    relations_created = 0

    if include_relations:
        subclass_pred = rdflib.URIRef(RDFS_SUBCLASSOF)
        broader_pred = rdflib.URIRef(SKOS_BROADER)
        narrower_pred = rdflib.URIRef(SKOS_NARROWER)
        related_pred = rdflib.URIRef(SKOS_RELATED)

        relation_pairs = set()  # (source_id, target_id, type) dedup

        for entity in named:
            uri = str(entity)
            child_term = uri_to_term.get(uri)
            if not child_term:
                continue

            # rdfs:subClassOf and skos:broader → "broader" relation (child → parent)
            for pred in (subclass_pred, broader_pred):
                for parent in g.objects(entity, pred):
                    if not isinstance(parent, rdflib.URIRef):
                        continue
                    parent_uri = str(parent)
                    parent_term = uri_to_term.get(parent_uri)
                    if not parent_term or parent_term.id == child_term.id:
                        continue

                    key = (child_term.id, parent_term.id, "broader")
                    if key in relation_pairs:
                        continue
                    relation_pairs.add(key)

                    # Check if relation already exists
                    existing_rel = db.query(GlossaryRelation).filter(
                        GlossaryRelation.source_term_id == child_term.id,
                        GlossaryRelation.target_term_id == parent_term.id,
                        GlossaryRelation.relation_type == "broader",
                    ).first()

                    if not existing_rel:
                        db.add(GlossaryRelation(
                            source_term_id=child_term.id,
                            target_term_id=parent_term.id,
                            relation_type="broader",
                            description=f"Imported from {domain} ontology",
                            created_by=created_by,
                            source="auto_ontology",
                            confidence=1.0,
                        ))
                        relations_created += 1

            # skos:related → "related" relation
            for related in g.objects(entity, related_pred):
                if not isinstance(related, rdflib.URIRef):
                    continue
                related_uri = str(related)
                related_term = uri_to_term.get(related_uri)
                if not related_term or related_term.id == child_term.id:
                    continue

                key = (child_term.id, related_term.id, "related")
                rev_key = (related_term.id, child_term.id, "related")
                if key in relation_pairs or rev_key in relation_pairs:
                    continue
                relation_pairs.add(key)

                existing_rel = db.query(GlossaryRelation).filter(
                    GlossaryRelation.source_term_id == child_term.id,
                    GlossaryRelation.target_term_id == related_term.id,
                    GlossaryRelation.relation_type == "related",
                ).first()

                if not existing_rel:
                    db.add(GlossaryRelation(
                        source_term_id=child_term.id,
                        target_term_id=related_term.id,
                        relation_type="related",
                        description=f"Imported from {domain} ontology",
                        created_by=created_by,
                        source="auto_ontology",
                        confidence=1.0,
                    ))
                    relations_created += 1

        db.flush()
        log.info(f"Relations: {relations_created} created")

    db.commit()

    return {
        "imported": imported,
        "skipped": skipped,
        "updated": updated,
        "relations_created": relations_created,
        "errors": errors,
        "domain": domain,
        "ontology_title": onto_title,
    }
