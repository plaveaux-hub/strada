"""
Tests for ontology_import_service.

Uses in-memory RDF graphs to test OWL and SKOS parsing
without requiring external downloads.
"""

import pytest
import tempfile
import os
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.models import Base, GlossaryTerm, GlossaryDefinition, GlossaryRelation


@pytest.fixture
def engine():
    e = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(e)
    return e


@pytest.fixture
def db(engine):
    Session = sessionmaker(bind=engine)
    session = Session()
    yield session
    session.close()


# ── Minimal OWL ontology ──

OWL_SAMPLE = """<?xml version="1.0"?>
<rdf:RDF xmlns="http://example.org/test#"
     xml:base="http://example.org/test"
     xmlns:owl="http://www.w3.org/2002/07/owl#"
     xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
     xmlns:rdfs="http://www.w3.org/2000/01/rdf-schema#"
     xmlns:obo="http://purl.obolibrary.org/obo/"
     xmlns:dc="http://purl.org/dc/elements/1.1/"
     xmlns:terms="http://purl.org/dc/terms/">

    <owl:Ontology rdf:about="http://example.org/test">
        <terms:title xml:lang="en">Test Ontology</terms:title>
        <dc:description xml:lang="en">A test ontology for unit tests.</dc:description>
        <owl:versionInfo>1.0</owl:versionInfo>
    </owl:Ontology>

    <owl:Class rdf:about="http://example.org/test#DataManagement">
        <rdfs:label xml:lang="en">Data Management</rdfs:label>
        <obo:IAO_0000115 xml:lang="en">The development, execution, and supervision of plans, policies, programs, and practices that deliver, control, protect, and enhance the value of data.</obo:IAO_0000115>
        <obo:IAO_0000112 xml:lang="en">Managing a data warehouse is an example of data management.</obo:IAO_0000112>
    </owl:Class>

    <owl:Class rdf:about="http://example.org/test#DataGovernance">
        <rdfs:label xml:lang="en">Data Governance</rdfs:label>
        <rdfs:subClassOf rdf:resource="http://example.org/test#DataManagement"/>
        <obo:IAO_0000115 xml:lang="en">The exercise of authority and control over the management of data assets.</obo:IAO_0000115>
    </owl:Class>

    <owl:Class rdf:about="http://example.org/test#DataQuality">
        <rdfs:label xml:lang="en">Data Quality</rdfs:label>
        <rdfs:subClassOf rdf:resource="http://example.org/test#DataManagement"/>
        <obo:IAO_0000115 xml:lang="en">The planning and implementation of quality management techniques to measure, assess, and improve the fitness of data for use.</obo:IAO_0000115>
    </owl:Class>

    <owl:Class rdf:about="http://example.org/test#MetadataManagement">
        <rdfs:label xml:lang="en">Metadata Management</rdfs:label>
        <rdfs:subClassOf rdf:resource="http://example.org/test#DataManagement"/>
    </owl:Class>

    <owl:Class rdf:about="http://example.org/test#Deprecated">
        <rdfs:label xml:lang="en">Deprecated Class</rdfs:label>
        <owl:deprecated rdf:datatype="http://www.w3.org/2001/XMLSchema#boolean">true</owl:deprecated>
    </owl:Class>
</rdf:RDF>
"""

SKOS_SAMPLE = """<?xml version="1.0"?>
<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
         xmlns:skos="http://www.w3.org/2004/02/skos/core#"
         xmlns:rdfs="http://www.w3.org/2000/01/rdf-schema#"
         xmlns:dc="http://purl.org/dc/elements/1.1/"
         xmlns:owl="http://www.w3.org/2002/07/owl#"
         xmlns:terms="http://purl.org/dc/terms/">

    <owl:Ontology rdf:about="http://example.org/skos-test">
        <terms:title xml:lang="en">SKOS Test Vocabulary</terms:title>
    </owl:Ontology>

    <skos:Concept rdf:about="http://example.org/skos-test#Analytics">
        <skos:prefLabel xml:lang="en">Analytics</skos:prefLabel>
        <skos:prefLabel xml:lang="fr">Analytique</skos:prefLabel>
        <skos:definition xml:lang="en">The process of examining data to find patterns.</skos:definition>
        <skos:example xml:lang="en">Business intelligence dashboards.</skos:example>
        <skos:altLabel xml:lang="en">Data Analytics</skos:altLabel>
    </skos:Concept>

    <skos:Concept rdf:about="http://example.org/skos-test#Reporting">
        <skos:prefLabel xml:lang="en">Reporting</skos:prefLabel>
        <skos:definition xml:lang="en">The process of producing structured reports from data.</skos:definition>
        <skos:broader rdf:resource="http://example.org/skos-test#Analytics"/>
    </skos:Concept>

    <skos:Concept rdf:about="http://example.org/skos-test#Dashboard">
        <skos:prefLabel xml:lang="en">Dashboard</skos:prefLabel>
        <skos:broader rdf:resource="http://example.org/skos-test#Reporting"/>
        <skos:related rdf:resource="http://example.org/skos-test#Analytics"/>
    </skos:Concept>
</rdf:RDF>
"""


def _write_temp(content: str, suffix: str = ".owl") -> str:
    f = tempfile.NamedTemporaryFile(mode="w", suffix=suffix, delete=False, encoding="utf-8")
    f.write(content)
    f.close()
    return f.name


@pytest.mark.requires_rdflib
class TestInspectOntology:

    def test_inspect_owl(self):
        from packages.glossary.services import ontology_import_service
        path = _write_temp(OWL_SAMPLE, ".owl")
        try:
            result = ontology_import_service.inspect_ontology(path)
            assert result["total_classes"] == 4  # Deprecated excluded
            assert result["classes_with_labels"] == 4
            assert result["classes_with_definitions"] >= 3
            assert result["ontology_title"] == "Test Ontology"
            assert "en" in result["languages"]
            assert len(result["preview"]) > 0
        finally:
            os.unlink(path)

    def test_inspect_skos(self):
        from packages.glossary.services import ontology_import_service
        path = _write_temp(SKOS_SAMPLE, ".rdf")
        try:
            result = ontology_import_service.inspect_ontology(path, format="xml")
            assert result["total_classes"] == 3
            assert result["classes_with_labels"] == 3
            assert "fr" in result["languages"]
            assert result["ontology_title"] == "SKOS Test Vocabulary"
        finally:
            os.unlink(path)

    def test_inspect_preview_has_parents(self):
        from packages.glossary.services import ontology_import_service
        path = _write_temp(OWL_SAMPLE, ".owl")
        try:
            result = ontology_import_service.inspect_ontology(path)
            # DataGovernance should show parent DataManagement
            parents = [p["parent_label"] for p in result["preview"] if p.get("parent_label")]
            assert len(parents) > 0  # At least some classes have parents
        finally:
            os.unlink(path)


@pytest.mark.requires_rdflib
class TestImportOntologyOWL:

    def test_import_owl_creates_terms(self, db):
        from packages.glossary.services import ontology_import_service
        path = _write_temp(OWL_SAMPLE, ".owl")
        try:
            result = ontology_import_service.import_ontology(
                db, source=path, domain="TEST", created_by=1,
            )
            assert result["imported"] == 4
            assert result["domain"] == "TEST"
            assert result["ontology_title"] == "Test Ontology"

            terms = db.query(GlossaryTerm).filter(GlossaryTerm.domain == "TEST").all()
            assert len(terms) == 4
            names = {t.term for t in terms}
            assert "Data Management" in names
            assert "Data Governance" in names
            assert "Data Quality" in names
            assert "Metadata Management" in names
        finally:
            os.unlink(path)

    def test_import_owl_creates_definitions(self, db):
        from packages.glossary.services import ontology_import_service
        path = _write_temp(OWL_SAMPLE, ".owl")
        try:
            ontology_import_service.import_ontology(
                db, source=path, domain="TDEF", created_by=1,
            )
            dm = db.query(GlossaryTerm).filter(
                GlossaryTerm.domain == "TDEF",
                GlossaryTerm.term == "Data Management",
            ).first()
            assert dm is not None
            defs = db.query(GlossaryDefinition).filter(
                GlossaryDefinition.term_id == dm.id,
            ).all()
            assert len(defs) == 1
            assert "data" in defs[0].definition.lower()
            assert defs[0].example is not None  # Has IAO example
        finally:
            os.unlink(path)

    def test_import_owl_creates_broader_relations(self, db):
        from packages.glossary.services import ontology_import_service
        path = _write_temp(OWL_SAMPLE, ".owl")
        try:
            result = ontology_import_service.import_ontology(
                db, source=path, domain="TREL", created_by=1,
            )
            assert result["relations_created"] == 3  # DG→DM, DQ→DM, MM→DM

            rels = db.query(GlossaryRelation).filter(
                GlossaryRelation.source == "auto_ontology",
            ).all()
            assert len(rels) == 3
            assert all(r.relation_type == "broader" for r in rels)
        finally:
            os.unlink(path)

    def test_import_skips_deprecated(self, db):
        from packages.glossary.services import ontology_import_service
        path = _write_temp(OWL_SAMPLE, ".owl")
        try:
            result = ontology_import_service.import_ontology(
                db, source=path, domain="TDEP", created_by=1,
            )
            terms = db.query(GlossaryTerm).filter(GlossaryTerm.domain == "TDEP").all()
            names = {t.term for t in terms}
            assert "Deprecated Class" not in names
        finally:
            os.unlink(path)

    def test_import_duplicate_skip(self, db):
        from packages.glossary.services import ontology_import_service
        path = _write_temp(OWL_SAMPLE, ".owl")
        try:
            r1 = ontology_import_service.import_ontology(
                db, source=path, domain="TDUP", created_by=1,
            )
            assert r1["imported"] == 4

            r2 = ontology_import_service.import_ontology(
                db, source=path, domain="TDUP", created_by=1,
                duplicate_strategy="skip",
            )
            assert r2["imported"] == 0
            assert r2["skipped"] == 4

            total = db.query(GlossaryTerm).filter(GlossaryTerm.domain == "TDUP").count()
            assert total == 4  # No duplicates
        finally:
            os.unlink(path)

    def test_import_without_relations(self, db):
        from packages.glossary.services import ontology_import_service
        path = _write_temp(OWL_SAMPLE, ".owl")
        try:
            result = ontology_import_service.import_ontology(
                db, source=path, domain="TNOR", created_by=1,
                include_relations=False,
            )
            assert result["imported"] == 4
            assert result["relations_created"] == 0
        finally:
            os.unlink(path)

    def test_import_without_definitions(self, db):
        from packages.glossary.services import ontology_import_service
        path = _write_temp(OWL_SAMPLE, ".owl")
        try:
            ontology_import_service.import_ontology(
                db, source=path, domain="TNODEF", created_by=1,
                include_definitions=False,
            )
            defs = db.query(GlossaryDefinition).join(GlossaryTerm).filter(
                GlossaryTerm.domain == "TNODEF",
            ).count()
            assert defs == 0
        finally:
            os.unlink(path)

    def test_uri_filter(self, db):
        from packages.glossary.services import ontology_import_service
        path = _write_temp(OWL_SAMPLE, ".owl")
        try:
            result = ontology_import_service.import_ontology(
                db, source=path, domain="TFILT", created_by=1,
                uri_filter="DataGovernance",
            )
            assert result["imported"] == 1
            t = db.query(GlossaryTerm).filter(GlossaryTerm.domain == "TFILT").first()
            assert t.term == "Data Governance"
        finally:
            os.unlink(path)


@pytest.mark.requires_rdflib
class TestImportOntologySKOS:

    def test_import_skos_creates_terms(self, db):
        from packages.glossary.services import ontology_import_service
        path = _write_temp(SKOS_SAMPLE, ".rdf")
        try:
            result = ontology_import_service.import_ontology(
                db, source=path, domain="SKOS_T", created_by=1, format="xml",
            )
            assert result["imported"] == 3
            names = {t.term for t in db.query(GlossaryTerm).filter(
                GlossaryTerm.domain == "SKOS_T",
            ).all()}
            assert names == {"Analytics", "Reporting", "Dashboard"}
        finally:
            os.unlink(path)

    def test_import_skos_broader_and_related(self, db):
        from packages.glossary.services import ontology_import_service
        path = _write_temp(SKOS_SAMPLE, ".rdf")
        try:
            result = ontology_import_service.import_ontology(
                db, source=path, domain="SKOS_R", created_by=1, format="xml",
            )
            # Reporting→Analytics (broader), Dashboard→Reporting (broader), Dashboard↔Analytics (related)
            assert result["relations_created"] == 3

            broaders = db.query(GlossaryRelation).filter(
                GlossaryRelation.relation_type == "broader",
                GlossaryRelation.source == "auto_ontology",
            ).count()
            relateds = db.query(GlossaryRelation).filter(
                GlossaryRelation.relation_type == "related",
                GlossaryRelation.source == "auto_ontology",
            ).count()
            assert broaders == 2
            assert relateds == 1
        finally:
            os.unlink(path)

    def test_import_skos_definitions_with_examples(self, db):
        from packages.glossary.services import ontology_import_service
        path = _write_temp(SKOS_SAMPLE, ".rdf")
        try:
            ontology_import_service.import_ontology(
                db, source=path, domain="SKOS_D", created_by=1, format="xml",
            )
            analytics = db.query(GlossaryTerm).filter(
                GlossaryTerm.domain == "SKOS_D",
                GlossaryTerm.term == "Analytics",
            ).first()
            d = db.query(GlossaryDefinition).filter(
                GlossaryDefinition.term_id == analytics.id,
            ).first()
            assert d is not None
            assert "patterns" in d.definition
            assert d.example is not None
        finally:
            os.unlink(path)


class TestDetectFormat:

    def test_owl_extension(self):
        from packages.glossary.services.ontology_import_service import _detect_format
        assert _detect_format("/path/to/file.owl") == "xml"
        assert _detect_format("https://example.org/onto.owl") == "xml"

    def test_ttl_extension(self):
        from packages.glossary.services.ontology_import_service import _detect_format
        assert _detect_format("/path/to/file.ttl") == "turtle"

    def test_jsonld_extension(self):
        from packages.glossary.services.ontology_import_service import _detect_format
        assert _detect_format("schema.jsonld") == "json-ld"

    def test_default_xml(self):
        from packages.glossary.services.ontology_import_service import _detect_format
        assert _detect_format("no_extension") == "xml"
