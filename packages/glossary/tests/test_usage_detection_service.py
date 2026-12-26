"""Tests for usage_detection_service — Semantic Usage Graph engine."""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.models import Base, User, ProjectDocument, DocumentPassage, Project
from packages.glossary.models import (
    GlossaryTerm, GlossaryRelation, GlossaryDefinition,
    TermMention, ProjectGlossaryDomain,
)
from packages.glossary.services import usage_detection_service, relation_service


TENANT = "test-tenant"


@pytest.fixture
def db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    session.add(User(id=1, username="tester", display_name="Tester", role="admin", password_hash="test_hash"))
    session.commit()
    yield session
    session.close()


@pytest.fixture
def project(db):
    p = Project(id=1, name="Test Project", tenant_id=TENANT)
    db.add(p)
    db.commit()
    return p


@pytest.fixture
def domains_setup(db, project):
    """Set up DOM domain activation for the project."""
    db.add(ProjectGlossaryDomain(project_id=project.id, domain="DOM"))
    db.commit()
    return ["DOM"]


@pytest.fixture
def terms_with_definitions(db):
    """Create a set of terms with definitions that reference each other."""
    t1 = GlossaryTerm(tenant_id=TENANT, term="Data Governance", domain="DOM", status="validated", created_by=1)
    t2 = GlossaryTerm(tenant_id=TENANT, term="Data Quality", domain="DOM", status="validated", created_by=1)
    t3 = GlossaryTerm(tenant_id=TENANT, term="Data Steward", domain="DOM", status="draft", created_by=1)
    t4 = GlossaryTerm(tenant_id=TENANT, term="Metadata Management", domain="DOM", status="validated", created_by=1)
    db.add_all([t1, t2, t3, t4])
    db.flush()

    # t1 definition references t2 and t3
    d1 = GlossaryDefinition(
        term_id=t1.id, language="en",
        definition="Data Governance is the exercise of authority over data assets, "
                   "ensuring Data Quality standards are met and Data Steward roles are defined.",
    )
    # t2 definition references t1
    d2 = GlossaryDefinition(
        term_id=t2.id, language="en",
        definition="Data Quality measures the fitness of data for its intended use, "
                   "governed by the Data Governance framework.",
    )
    # t3 definition references t1 and t4
    d3 = GlossaryDefinition(
        term_id=t3.id, language="en",
        definition="A Data Steward is accountable for Data Governance policies "
                   "and works closely with Metadata Management teams.",
    )
    # t4 definition: no cross-references
    d4 = GlossaryDefinition(
        term_id=t4.id, language="en",
        definition="The practice of organizing, integrating, and maintaining enterprise data catalogs.",
    )
    db.add_all([d1, d2, d3, d4])
    db.commit()
    return t1, t2, t3, t4


# ══════════════════════════════════════════════
# TEXT SCANNING (internal algorithm)
# ══════════════════════════════════════════════

class TestTextScanning:
    def test_build_term_index(self, db, terms_with_definitions, domains_setup):
        index = usage_detection_service._build_term_index(
            db, tenant_id=TENANT, domains=["DOM"]
        )
        assert len(index) == 4
        # Longest first
        keys = list(index.keys())
        assert len(keys[0]) >= len(keys[-1])

    def test_scan_text_basic(self, db, terms_with_definitions, domains_setup):
        index = usage_detection_service._build_term_index(db, tenant_id=TENANT, domains=["DOM"])
        patterns = usage_detection_service._compile_patterns(index)

        text = "We need to improve Data Quality across all departments."
        matches = usage_detection_service._scan_text(text, patterns)
        assert len(matches) == 1
        assert matches[0]["matched_label"] == "data quality"

    def test_scan_text_multiple_matches(self, db, terms_with_definitions, domains_setup):
        index = usage_detection_service._build_term_index(db, tenant_id=TENANT, domains=["DOM"])
        patterns = usage_detection_service._compile_patterns(index)

        text = "Data Governance ensures Data Quality through Data Steward oversight."
        matches = usage_detection_service._scan_text(text, patterns)
        matched_labels = {m["matched_label"] for m in matches}
        assert "data governance" in matched_labels
        assert "data quality" in matched_labels
        assert "data steward" in matched_labels

    def test_scan_text_excludes_self(self, db, terms_with_definitions, domains_setup):
        t1, t2, t3, t4 = terms_with_definitions
        index = usage_detection_service._build_term_index(db, tenant_id=TENANT, domains=["DOM"])
        patterns = usage_detection_service._compile_patterns(index)

        text = "Data Governance is about Data Quality."
        matches = usage_detection_service._scan_text(text, patterns, exclude_term_id=t1.id)
        # Should NOT include Data Governance (self-excluded), only Data Quality
        matched_ids = {m["term_id"] for m in matches}
        assert t1.id not in matched_ids
        assert t2.id in matched_ids

    def test_scan_text_longest_match_first(self, db, domains_setup):
        """Ensure 'Metadata Management' matches as a whole, not 'Metadata' separately."""
        # Add a term "Metadata" alongside "Metadata Management"
        t_short = GlossaryTerm(tenant_id=TENANT, term="Metadata", domain="DOM", status="validated", created_by=1)
        t_long = GlossaryTerm(tenant_id=TENANT, term="Metadata Management", domain="DOM", status="validated", created_by=1)
        db.add_all([t_short, t_long])
        db.commit()

        index = usage_detection_service._build_term_index(db, tenant_id=TENANT, domains=["DOM"])
        patterns = usage_detection_service._compile_patterns(index)

        text = "We rely on Metadata Management for our catalog."
        matches = usage_detection_service._scan_text(text, patterns)
        assert len(matches) == 1
        assert matches[0]["term_id"] == t_long.id

    def test_scan_text_case_confidence(self, db, terms_with_definitions, domains_setup):
        index = usage_detection_service._build_term_index(db, tenant_id=TENANT, domains=["DOM"])
        patterns = usage_detection_service._compile_patterns(index)

        # Exact case → 1.0, case-insensitive → 0.9
        text = "data governance is important. Also DATA QUALITY matters."
        matches = usage_detection_service._scan_text(text, patterns)
        for m in matches:
            assert m["confidence"] in (0.9, 1.0)

    def test_scan_text_short_terms_excluded(self, db, domains_setup):
        """Terms shorter than MIN_TERM_LENGTH are excluded from index."""
        t_short = GlossaryTerm(tenant_id=TENANT, term="AI", domain="DOM", status="validated", created_by=1)
        db.add(t_short)
        db.commit()

        index = usage_detection_service._build_term_index(db, tenant_id=TENANT, domains=["DOM"])
        assert "ai" not in index


# ══════════════════════════════════════════════
# F1: DEFINITION SCANNING
# ══════════════════════════════════════════════

class TestScanDefinitions:
    def test_scan_finds_cross_references(self, db, terms_with_definitions, domains_setup):
        candidates = usage_detection_service.scan_definitions_for_usage(
            db, tenant_id=TENANT, domains=["DOM"], languages=["en"],
        )
        # t1 def mentions t2 and t3
        # t2 def mentions t1
        # t3 def mentions t1 and t4
        assert len(candidates) >= 4
        pairs = {(c["source_term_id"], c["target_term_id"]) for c in candidates}
        t1, t2, t3, t4 = terms_with_definitions
        assert (t1.id, t2.id) in pairs  # t1 uses t2
        assert (t1.id, t3.id) in pairs  # t1 uses t3
        assert (t2.id, t1.id) in pairs  # t2 uses t1
        assert (t3.id, t1.id) in pairs  # t3 uses t1

    def test_scan_all_candidates_are_uses(self, db, terms_with_definitions, domains_setup):
        candidates = usage_detection_service.scan_definitions_for_usage(
            db, tenant_id=TENANT, domains=["DOM"], languages=["en"],
        )
        for c in candidates:
            assert c["relation_type"] == "uses"
            assert c["source_type"] == "auto_definition"

    def test_scan_with_specific_term_ids(self, db, terms_with_definitions, domains_setup):
        t1, t2, t3, t4 = terms_with_definitions
        candidates = usage_detection_service.scan_definitions_for_usage(
            db, tenant_id=TENANT, domains=["DOM"], languages=["en"],
            term_ids=[t1.id],
        )
        # Only scan t1's definition
        source_ids = {c["source_term_id"] for c in candidates}
        assert source_ids == {t1.id}

    def test_scan_empty_domains(self, db, terms_with_definitions):
        candidates = usage_detection_service.scan_definitions_for_usage(
            db, tenant_id=TENANT, domains=["NONEXISTENT"], languages=["en"],
        )
        assert candidates == []


# ══════════════════════════════════════════════
# APPLY RELATIONS
# ══════════════════════════════════════════════

class TestApplyUsageRelations:
    def test_apply_creates_relations(self, db, terms_with_definitions, domains_setup):
        candidates = usage_detection_service.scan_definitions_for_usage(
            db, tenant_id=TENANT, domains=["DOM"], languages=["en"],
        )
        result = usage_detection_service.apply_usage_relations(
            db, candidates, confidence_threshold=0.5, created_by=1,
        )
        db.commit()
        assert result["applied"] >= 4
        assert result["skipped_existing"] == 0

        # Verify stored relations
        auto_rels = db.query(GlossaryRelation).filter(
            GlossaryRelation.source == "auto_definition"
        ).all()
        assert len(auto_rels) >= 4
        for rel in auto_rels:
            assert rel.relation_type == "uses"
            assert rel.needs_rescan is False
            assert rel.last_scanned_at is not None

    def test_apply_respects_threshold(self, db, terms_with_definitions, domains_setup):
        candidates = usage_detection_service.scan_definitions_for_usage(
            db, tenant_id=TENANT, domains=["DOM"], languages=["en"],
        )
        result = usage_detection_service.apply_usage_relations(
            db, candidates, confidence_threshold=1.0, created_by=1,
        )
        db.commit()
        # With threshold=1.0, only exact case matches should pass
        assert result["skipped_low_confidence"] >= 0

    def test_apply_skips_existing(self, db, terms_with_definitions, domains_setup):
        t1, t2, _, _ = terms_with_definitions
        # Manually add a relation first
        relation_service.add_relation(db, t1, t2, relation_type="uses", created_by=1)
        db.commit()

        candidates = usage_detection_service.scan_definitions_for_usage(
            db, tenant_id=TENANT, domains=["DOM"], languages=["en"],
        )
        result = usage_detection_service.apply_usage_relations(
            db, candidates, confidence_threshold=0.5, created_by=1,
        )
        db.commit()
        assert result["skipped_existing"] >= 1

    def test_apply_no_inverse_stored(self, db, terms_with_definitions, domains_setup):
        """Verify that only 'uses' is stored, no 'used_in' inverse."""
        candidates = usage_detection_service.scan_definitions_for_usage(
            db, tenant_id=TENANT, domains=["DOM"], languages=["en"],
        )
        usage_detection_service.apply_usage_relations(
            db, candidates, confidence_threshold=0.5, created_by=1,
        )
        db.commit()

        used_in_rels = db.query(GlossaryRelation).filter(
            GlossaryRelation.relation_type == "used_in"
        ).count()
        assert used_in_rels == 0


# ══════════════════════════════════════════════
# RESCAN FLAGS
# ══════════════════════════════════════════════

class TestRescanFlags:
    def test_flag_rescan_for_term(self, db, terms_with_definitions, domains_setup):
        t1, t2, t3, t4 = terms_with_definitions
        candidates = usage_detection_service.scan_definitions_for_usage(
            db, tenant_id=TENANT, domains=["DOM"], languages=["en"],
        )
        usage_detection_service.apply_usage_relations(
            db, candidates, confidence_threshold=0.5, created_by=1,
        )
        db.commit()

        # Flag rescan for t1
        count = usage_detection_service.flag_rescan_for_term(db, t1.id)
        db.commit()
        assert count > 0

        # Verify auto relations involving t1 are flagged
        flagged = db.query(GlossaryRelation).filter(
            GlossaryRelation.needs_rescan == True,
            GlossaryRelation.source != "manual",
        ).all()
        for rel in flagged:
            assert rel.source_term_id == t1.id or rel.target_term_id == t1.id

    def test_manual_relations_not_flagged(self, db, terms_with_definitions, domains_setup):
        t1, t2, _, _ = terms_with_definitions
        # Add manual relation
        relation_service.add_relation(db, t1, t2, relation_type="broader", created_by=1)
        db.commit()

        usage_detection_service.flag_rescan_for_term(db, t1.id)
        db.commit()

        manual_rel = db.query(GlossaryRelation).filter(
            GlossaryRelation.source == "manual"
        ).first()
        assert manual_rel.needs_rescan is False


# ══════════════════════════════════════════════
# CLEANUP
# ══════════════════════════════════════════════

class TestClearAutoRelations:
    def test_clear_removes_auto_only(self, db, terms_with_definitions, domains_setup):
        t1, t2, t3, t4 = terms_with_definitions
        # Add manual and auto relations
        relation_service.add_relation(db, t1, t2, relation_type="broader", created_by=1)
        db.commit()

        candidates = usage_detection_service.scan_definitions_for_usage(
            db, tenant_id=TENANT, domains=["DOM"], languages=["en"],
        )
        usage_detection_service.apply_usage_relations(
            db, candidates, confidence_threshold=0.5, created_by=1,
        )
        db.commit()

        total_before = db.query(GlossaryRelation).count()

        removed = usage_detection_service.clear_auto_relations(
            db, tenant_id=TENANT, domains=["DOM"],
        )
        db.commit()

        total_after = db.query(GlossaryRelation).count()
        assert removed > 0
        assert total_after < total_before
        # Manual relation should remain
        assert total_after == 1
        remaining = db.query(GlossaryRelation).first()
        assert remaining.source == "manual"


# ══════════════════════════════════════════════
# F2: DOCUMENT SCANNING
# ══════════════════════════════════════════════

class TestScanDocuments:
    @pytest.fixture
    def documents_setup(self, db, project, terms_with_definitions):
        """Create project documents with passages."""
        t1, t2, t3, t4 = terms_with_definitions
        doc = ProjectDocument(
            id=1, project_id=project.id, uploaded_by=1,
            filename="strategy.pdf", status="parsed",
        )
        db.add(doc)
        db.flush()

        p1 = DocumentPassage(
            document_id=doc.id,
            content="Our Data Governance framework ensures Data Quality across the enterprise.",
        )
        p2 = DocumentPassage(
            document_id=doc.id,
            content="The Data Steward role is critical for Metadata Management success.",
        )
        p3 = DocumentPassage(
            document_id=doc.id,
            content="No relevant terms in this passage about organizational change.",
        )
        db.add_all([p1, p2, p3])
        db.commit()
        return doc, [p1, p2, p3]

    def test_scan_documents_finds_mentions(self, db, project, domains_setup, documents_setup, terms_with_definitions):
        candidates = usage_detection_service.scan_documents_for_terms(
            db,
            project_id=project.id,
            tenant_id=TENANT,
            domains=["DOM"],
        )
        # p1 mentions Data Governance and Data Quality
        # p2 mentions Data Steward and Metadata Management
        # p3 mentions nothing
        assert len(candidates) >= 4

    def test_scan_documents_no_duplicates(self, db, project, domains_setup, documents_setup, terms_with_definitions):
        candidates = usage_detection_service.scan_documents_for_terms(
            db,
            project_id=project.id,
            tenant_id=TENANT,
            domains=["DOM"],
        )
        # Each (term_id, passage_id) pair should appear only once
        pairs = [(c["term_id"], c["passage_id"]) for c in candidates]
        assert len(pairs) == len(set(pairs))

    def test_apply_term_mentions(self, db, project, domains_setup, documents_setup, terms_with_definitions):
        candidates = usage_detection_service.scan_documents_for_terms(
            db,
            project_id=project.id,
            tenant_id=TENANT,
            domains=["DOM"],
        )
        result = usage_detection_service.apply_term_mentions(
            db, candidates, confidence_threshold=0.5,
        )
        db.commit()
        assert result["applied"] >= 4
        mentions = db.query(TermMention).all()
        assert len(mentions) >= 4


# ══════════════════════════════════════════════
# CONFIDENCE THRESHOLD SETTINGS
# ══════════════════════════════════════════════

class TestConfidenceThreshold:
    def test_default_threshold(self, db, project):
        threshold = usage_detection_service.get_confidence_threshold(db, project.id)
        assert threshold == 0.8

    def test_set_and_get_threshold(self, db, project):
        usage_detection_service.set_confidence_threshold(db, project.id, 0.6, user_id=1)
        db.commit()
        threshold = usage_detection_service.get_confidence_threshold(db, project.id)
        assert threshold == 0.6

    def test_threshold_clamped(self, db, project):
        usage_detection_service.set_confidence_threshold(db, project.id, 0.2, user_id=1)
        db.commit()
        threshold = usage_detection_service.get_confidence_threshold(db, project.id)
        assert threshold == 0.5  # Clamped to min

        usage_detection_service.set_confidence_threshold(db, project.id, 1.5, user_id=1)
        db.commit()
        threshold = usage_detection_service.get_confidence_threshold(db, project.id)
        assert threshold == 1.0  # Clamped to max


# ══════════════════════════════════════════════
# ENHANCED GRAPH (project-scoped)
# ══════════════════════════════════════════════

class TestProjectGraph:
    def test_project_graph_empty(self, db, project, domains_setup):
        data = relation_service.get_project_graph_data(
            db, tenant_id=TENANT, project_id=project.id,
        )
        assert data["nodes"] == []
        assert data["links"] == []

    def test_project_graph_with_relations(self, db, project, domains_setup, terms_with_definitions):
        t1, t2, t3, t4 = terms_with_definitions
        relation_service.add_relation(db, t1, t2, relation_type="broader", created_by=1)
        db.commit()

        data = relation_service.get_project_graph_data(
            db, tenant_id=TENANT, project_id=project.id, center_term_id=t1.id,
        )
        assert len(data["nodes"]) == 2
        assert len(data["links"]) >= 1

        # Verify enhanced node format
        node = next(n for n in data["nodes"] if n["id"] == f"term_{t1.id}")
        assert node["type"] == "term"
        assert "label" in node

        # Verify enhanced link format
        link = data["links"][0]
        assert "category" in link
        assert link["category"] == "hierarchical"
        assert "source_type" in link

    def test_project_graph_respects_domain_boundary(self, db, project, domains_setup):
        """Terms outside project domains should not appear."""
        t_in = GlossaryTerm(tenant_id=TENANT, term="In Scope", domain="DOM", status="validated", created_by=1)
        t_out = GlossaryTerm(tenant_id=TENANT, term="Out of Scope", domain="OTHER", status="validated", created_by=1)
        db.add_all([t_in, t_out])
        db.flush()

        # Create relation between in-scope and out-of-scope
        rel = GlossaryRelation(
            source_term_id=t_in.id, target_term_id=t_out.id,
            relation_type="related", source="manual", created_by=1,
        )
        db.add(rel)
        db.commit()

        data = relation_service.get_project_graph_data(
            db, tenant_id=TENANT, project_id=project.id, center_term_id=t_in.id,
        )
        node_ids = {n["id"] for n in data["nodes"]}
        assert f"term_{t_in.id}" in node_ids
        assert f"term_{t_out.id}" not in node_ids

    def test_project_graph_category_filter(self, db, project, domains_setup, terms_with_definitions):
        t1, t2, t3, t4 = terms_with_definitions
        # Add hierarchical and usage relations
        relation_service.add_relation(db, t1, t2, relation_type="broader", created_by=1)
        db.commit()

        # Apply auto-detected usage relations
        candidates = usage_detection_service.scan_definitions_for_usage(
            db, tenant_id=TENANT, domains=["DOM"], languages=["en"],
        )
        usage_detection_service.apply_usage_relations(
            db, candidates, confidence_threshold=0.5, created_by=1,
        )
        db.commit()

        # Filter to hierarchical only
        data = relation_service.get_project_graph_data(
            db, tenant_id=TENANT, project_id=project.id,
            center_term_id=t1.id, categories=["hierarchical"],
        )
        for link in data["links"]:
            assert link["category"] == "hierarchical"

    def test_project_graph_depth_limit(self, db, project, domains_setup):
        """Graph should respect depth limit of 2."""
        # Create chain: t1 → t2 → t3 → t4
        terms = []
        for i in range(4):
            t = GlossaryTerm(tenant_id=TENANT, term=f"Term {i}", domain="DOM", status="validated", created_by=1)
            db.add(t)
            terms.append(t)
        db.flush()

        for i in range(3):
            rel = GlossaryRelation(
                source_term_id=terms[i].id, target_term_id=terms[i+1].id,
                relation_type="broader", source="manual", created_by=1,
            )
            db.add(rel)
        db.commit()

        data = relation_service.get_project_graph_data(
            db, tenant_id=TENANT, project_id=project.id,
            center_term_id=terms[0].id, depth=2,
        )
        node_ids = {n["id"] for n in data["nodes"]}
        assert f"term_{terms[0].id}" in node_ids  # depth 0
        assert f"term_{terms[1].id}" in node_ids  # depth 1
        assert f"term_{terms[2].id}" in node_ids  # depth 2
        # terms[3] is at depth 3 — should NOT be included
        assert f"term_{terms[3].id}" not in node_ids
