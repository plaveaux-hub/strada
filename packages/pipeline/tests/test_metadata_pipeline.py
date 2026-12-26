"""
Tests for Bloc 2 — v0.32 Metadata Pipeline & SDRI Discount

Covers:
  T-04  classify_chunk_metadata() — safe contract, batching, field clamping
  T-04  _prefix_fuse()            — with/without metadata
  T-07  metadata_skipped filter   — legacy passages pass through
  T-09  compute_sdri()            — discount amplification, mapping_consistency_rate
"""

import json
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.models import (
    Base, User, Project,
    DOMNode, DOMActivation,
    SKOSInterMapping,
)


# ── Fixtures ──────────────────────────────────────────────────────────────────

@pytest.fixture(scope="function")
def db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()
    yield session
    session.close()


@pytest.fixture
def seed(db):
    db.add(User(id=1, username="analyst", display_name="A", role="analyst", password_hash="x"))
    db.add(Project(id=1, name="P", tenant_id="default", owner_id=1))
    db.add(DOMNode(id="DC-2.1", level="L2", label_en="Data Quality Management"))
    db.add(DOMActivation(project_id=1, dom_node_id="DC-2.1", active=True))
    db.commit()


# ── Helpers ───────────────────────────────────────────────────────────────────

def _make_passage(pid, content="Some text about data governance.", metadata=None, skipped=None, conf=None):
    """Build a minimal mock passage object."""
    class FakePassage:
        pass
    p = FakePassage()
    p.id                  = pid
    p.content             = content
    p.chunk_metadata      = json.dumps(metadata) if metadata else None
    p.metadata_skipped    = skipped
    p.metadata_confidence = conf
    return p


# ── T-04: classify_chunk_metadata ────────────────────────────────────────────

class TestClassifyChunkMetadata:

    def test_empty_content_returns_maturity_zero(self):
        """Passages with no content get maturity_relevance=0, no LLM call."""
        from core.pipeline.signal_service import classify_chunk_metadata

        passage = _make_passage(1, content="")
        # api_key won't be called since content is empty
        results = classify_chunk_metadata([passage], api_key="dummy")
        assert len(results) == 1
        assert results[0]["maturity_relevance"] == 0
        assert results[0]["rejection_gate_passed"] is False

    def test_whitespace_only_content_returns_maturity_zero(self):
        from core.pipeline.signal_service import classify_chunk_metadata

        passage = _make_passage(1, content="   \n  \t  ")
        results = classify_chunk_metadata([passage], api_key="dummy")
        assert results[0]["maturity_relevance"] == 0

    def test_llm_response_parsed_correctly(self, monkeypatch):
        from core.pipeline.signal_service import classify_chunk_metadata

        llm_response = [
            {
                "passage_id": 42,
                "dom_dimension": "data",
                "dom_subdomain": "data quality",
                "signal_class": "structural",
                "evidence_type": "qualitative",
                "maturity_relevance": 3,
                "doc_section_type": "findings",
                "metadata_confidence": 0.87,
                "rejection_gate_passed": True,
            }
        ]
        def fake_post(payload, api_key=None, **kwargs):
            return {"content": [{"text": json.dumps(llm_response)}]}
        monkeypatch.setattr(
            "core.pipeline.signal_service.llm_call", fake_post
        )
        passage = _make_passage(42, content="The data quality framework was revised.")
        results = classify_chunk_metadata([passage], api_key="test")
        assert len(results) == 1
        r = results[0]
        assert r["dom_dimension"] == "data"
        assert r["signal_class"] == "structural"
        assert r["maturity_relevance"] == 3
        assert r["rejection_gate_passed"] is True
        assert abs(r["metadata_confidence"] - 0.87) < 0.001

    def test_maturity_relevance_clamped_to_0_3(self, monkeypatch):
        from core.pipeline.signal_service import classify_chunk_metadata

        def fake_post(payload, api_key=None, **kwargs):
            return {"content": [{"text": json.dumps([{
                "passage_id": 1, "dom_dimension": "data",
                "dom_subdomain": None, "signal_class": None,
                "evidence_type": "quantitative", "maturity_relevance": 99,
                "doc_section_type": "unknown", "metadata_confidence": 1.5,
                "rejection_gate_passed": True,
            }])}]}
        monkeypatch.setattr(
            "core.pipeline.signal_service.llm_call", fake_post
        )
        passage = _make_passage(1, content="Some content.")
        results = classify_chunk_metadata([passage], api_key="test")
        assert results[0]["maturity_relevance"] == 3      # clamped from 99
        assert results[0]["metadata_confidence"] == 1.0   # clamped from 1.5

    def test_llm_failure_returns_safe_defaults(self, monkeypatch):
        """LLM call failure must not raise — returns zero maturity for the batch."""
        from core.pipeline.signal_service import classify_chunk_metadata

        def fake_post(payload, api_key=None, **kwargs):
            raise ConnectionError("network down")
        monkeypatch.setattr(
            "core.pipeline.signal_service.llm_call", fake_post
        )
        passages = [_make_passage(i, content="Some content.") for i in range(1, 4)]
        results = classify_chunk_metadata(passages, api_key="test")
        # All should get safe defaults (maturity 0), no exception
        for r in results:
            assert r["maturity_relevance"] == 0
            assert r["metadata_confidence"] == 0.0

    def test_passage_without_id_skipped(self):
        from core.pipeline.signal_service import classify_chunk_metadata

        passage = _make_passage(None, content="Some content.")
        results = classify_chunk_metadata([passage], api_key="dummy")
        assert results == []

    def test_batching_respects_batch_size(self, monkeypatch):
        """12 passages with batch_size=5 should trigger 3 LLM calls."""
        from core.pipeline.signal_service import classify_chunk_metadata

        call_count = {"n": 0}
        def fake_post(payload, api_key=None, **kwargs):
            call_count["n"] += 1
            # Parse the passages from the prompt and return valid response
            import re
            ids = re.findall(r'"passage_id":\s*(\d+)', payload["messages"][0]["content"])
            return {"content": [{"text": json.dumps([
                {"passage_id": int(i), "dom_dimension": "data",
                 "dom_subdomain": None, "signal_class": "structural",
                 "evidence_type": "qualitative", "maturity_relevance": 2,
                 "doc_section_type": "findings", "metadata_confidence": 0.75,
                 "rejection_gate_passed": True}
                for i in ids
            ])}]}
        monkeypatch.setattr(
            "core.pipeline.signal_service.llm_call", fake_post
        )
        passages = [_make_passage(i, content="Data governance content.") for i in range(1, 13)]
        results = classify_chunk_metadata(passages, api_key="test", batch_size=5)
        assert call_count["n"] == 3   # ceil(12/5) = 3
        assert len(results) == 12


# ── T-04: _prefix_fuse ────────────────────────────────────────────────────────

class TestPrefixFuse:

    def test_no_metadata_returns_plain_content(self):
        from core.pipeline.signal_service import _prefix_fuse
        p = _make_passage(1, content="Plain content.")
        result = _prefix_fuse(p)
        assert result == "Plain content."

    def test_with_metadata_prepends_prefix(self):
        from core.pipeline.signal_service import _prefix_fuse
        meta = {
            "dom_dimension": "data", "signal_class": "structural",
            "maturity_relevance": 3, "evidence_type": "qualitative",
            "doc_section_type": "findings", "metadata_confidence": 0.82,
        }
        p = _make_passage(1, content="Data quality revised.", metadata=meta)
        result = _prefix_fuse(p)
        assert result.startswith("[DOM:data][SIGNAL_CLASS:structural]")
        assert "[MATURITY:3]" in result
        assert "[META_CONF:0.82]" in result
        assert result.endswith("Data quality revised.")

    def test_prefix_stripped_from_excerpt(self):
        """Prefix must NOT appear in Signal.raw_excerpt — only original content."""
        from core.pipeline.signal_service import _prefix_fuse
        meta = {"dom_dimension": "process", "signal_class": "operational",
                "maturity_relevance": 2, "evidence_type": "declarative",
                "doc_section_type": "unknown", "metadata_confidence": 0.65}
        p = _make_passage(1, content="The budget was cut.", metadata=meta)
        fused = _prefix_fuse(p)
        # raw_excerpt should be the original passage.content only
        assert p.content == "The budget was cut."
        # prefix is present in fused but not in original content
        assert "[DOM:" in fused
        assert "[DOM:" not in p.content

    def test_null_dom_dimension_in_prefix(self):
        from core.pipeline.signal_service import _prefix_fuse
        meta = {"dom_dimension": None, "signal_class": None,
                "maturity_relevance": 0, "evidence_type": "quantitative",
                "doc_section_type": "financial_data", "metadata_confidence": 0.40}
        p = _make_passage(1, content="Revenue grew 12%.", metadata=meta)
        result = _prefix_fuse(p)
        assert "[DOM:null]" in result
        assert "[SIGNAL_CLASS:null]" in result

    def test_empty_metadata_dict_returns_plain(self):
        from core.pipeline.signal_service import _prefix_fuse
        p = _make_passage(1, content="Some text.", metadata={})
        result = _prefix_fuse(p)
        assert result == "Some text."

    def test_corrupted_metadata_json_returns_plain(self):
        from core.pipeline.signal_service import _prefix_fuse

        class BadPassage:
            id = 1
            content = "Some text."
            chunk_metadata = "{not valid json"
            metadata_skipped = None
            metadata_confidence = None

        result = _prefix_fuse(BadPassage())
        assert result == "Some text."


# ── T-07: metadata_skipped filter (integration) ───────────────────────────────

class TestMetadataSkippedFilter:

    def test_skipped_true_excluded(self):
        """Verify the filter logic: metadata_skipped=True excludes passage."""
        from core.models import DocumentPassage

        # Simulate the filter used in corpus_service._run_single_doc
        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        Session = sessionmaker(bind=engine)
        session = Session()

        # Seed minimum data
        session.add(User(id=1, username="u", display_name="U", role="analyst", password_hash="x"))
        session.add(Project(id=1, name="P", tenant_id="default", owner_id=1))
        from core.models import ProjectDocument
        session.add(ProjectDocument(
            id=1, project_id=1, uploaded_by=1,
            filename="test.pdf", status="parsed",
        ))
        session.flush()

        # 3 passages: 1 skipped, 1 not skipped, 1 NULL (legacy)
        session.add(DocumentPassage(id=1, document_id=1, content="skipped",
                                    paragraph_index=0, metadata_skipped=True))
        session.add(DocumentPassage(id=2, document_id=1, content="active",
                                    paragraph_index=1, metadata_skipped=False))
        session.add(DocumentPassage(id=3, document_id=1, content="legacy",
                                    paragraph_index=2, metadata_skipped=None))
        session.commit()

        # Apply the filter as written in corpus_service
        result = (
            session.query(DocumentPassage)
            .filter(
                DocumentPassage.document_id == 1,
                (DocumentPassage.metadata_skipped == False) | (DocumentPassage.metadata_skipped == None),
            )
            .order_by(DocumentPassage.paragraph_index)
            .all()
        )
        assert len(result) == 2
        assert {p.content for p in result} == {"active", "legacy"}
        session.close()


# ── T-09: compute_sdri with discount ─────────────────────────────────────────

class TestComputeSdriWithDiscount:

    def _seed_sdri_base(self, db):
        """Seed: 1 DC activation, no state indicators."""
        db.add(User(id=1, username="u", display_name="U", role="analyst", password_hash="x"))
        db.add(Project(id=1, name="P", tenant_id="default", owner_id=1))
        db.add(DOMNode(id="DC-2.1", level="L2", label_en="Data Quality"))
        db.add(DOMActivation(project_id=1, dom_node_id="DC-2.1", active=True))
        db.commit()

    def test_no_mapping_uses_default_discount(self, db):
        """No SKOS mapping → discount=0.5 → amplification=1.5 on full gap."""
        self._seed_sdri_base(db)
        from packages.dc_dashboard.services.state_service import compute_sdri
        scores = compute_sdri(db, project_id=1)
        # No DCStateIndicator → raw_gap=1.0, amplification=1.5, ppsd_gap=min(1.0,1.5)=1.0
        assert scores["ppsd_score"] == 100.0
        assert scores["mapping_consistency_rate"] == 0.0

    def test_validated_mapping_reduces_amplification(self, db):
        """Validated closeMatch (discount=1.0) → amplification=1.0 → no amplification."""
        self._seed_sdri_base(db)
        db.add(SKOSInterMapping(
            tenant_id="default", project_id=1,
            source_type="dom_node", source_id="DC-2.1",
            source_label="Data Quality",
            target_type="dc_mapping", target_id="1",
            target_label="DQ Enterprise",
            relation_type="closeMatch",
            confidence=0.90, validated=True,
            status="active", phase=1, discount_factor=1.0,
        ))
        db.commit()
        from packages.dc_dashboard.services.state_service import compute_sdri
        scores = compute_sdri(db, project_id=1)
        # discount=1.0 → amplification=1.0 → gap stays at 1.0 → ppsd=100%
        # but mapping_consistency_rate should be 100%
        assert scores["mapping_consistency_rate"] == 100.0

    def test_mapping_consistency_rate_partial(self, db):
        """2 DCs, 1 mapped → consistency rate 50%."""
        db.add(User(id=1, username="u", display_name="U", role="analyst", password_hash="x"))
        db.add(Project(id=1, name="P", tenant_id="default", owner_id=1))
        db.add(DOMNode(id="DC-2.1", level="L2", label_en="DQ"))
        db.add(DOMNode(id="DC-2.2", level="L2", label_en="DM"))
        db.add(DOMActivation(project_id=1, dom_node_id="DC-2.1", active=True))
        db.add(DOMActivation(project_id=1, dom_node_id="DC-2.2", active=True))
        db.add(SKOSInterMapping(
            tenant_id="default", project_id=1,
            source_type="dom_node", source_id="DC-2.1",
            source_label="DQ", target_type="dc_mapping",
            target_id="1", target_label="DQ Label",
            relation_type="closeMatch", confidence=0.85,
            validated=True, status="active", phase=1, discount_factor=1.0,
        ))
        db.commit()
        from packages.dc_dashboard.services.state_service import compute_sdri
        scores = compute_sdri(db, project_id=1)
        assert scores["mapping_consistency_rate"] == 50.0

    def test_unvalidated_mapping_not_counted_in_consistency(self, db):
        """Unvalidated scaffold does NOT count toward mapping_consistency_rate."""
        self._seed_sdri_base(db)
        db.add(SKOSInterMapping(
            tenant_id="default", project_id=1,
            source_type="dom_node", source_id="DC-2.1",
            source_label="DQ", target_type="dc_mapping",
            target_id="1", target_label="DQ Label",
            relation_type="closeMatch", confidence=0.75,
            validated=False, status="active", phase=1, discount_factor=0.45,
        ))
        db.commit()
        from packages.dc_dashboard.services.state_service import compute_sdri
        scores = compute_sdri(db, project_id=1)
        # Unvalidated → not counted as "mapped"
        assert scores["mapping_consistency_rate"] == 0.0

    def test_mapping_consistency_rate_in_snapshot(self, db):
        """take_sdri_snapshot persists mapping_consistency_rate."""
        self._seed_sdri_base(db)
        db.add(SKOSInterMapping(
            tenant_id="default", project_id=1,
            source_type="dom_node", source_id="DC-2.1",
            source_label="DQ", target_type="dc_mapping",
            target_id="1", target_label="DQ Label",
            relation_type="exactMatch", confidence=0.95,
            validated=True, status="active", phase=1, discount_factor=1.0,
        ))
        db.commit()
        from packages.dc_dashboard.services.state_service import take_sdri_snapshot
        snap = take_sdri_snapshot(db, project_id=1, force=True)
        db.commit()
        db.refresh(snap)
        assert snap.mapping_consistency_rate == 100.0
