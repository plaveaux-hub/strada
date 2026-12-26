"""
Tests for packages/glossary/services/skos_mapping_service.py

Bloc 1 — v0.32 SKOS Inter-Schema Mapping.

All tests use an in-memory SQLite database seeded with the minimum
fixtures required: one Project, one User, one DOMNode, one DOMActivation,
one DCMapping, one OrgUnit.

LLM calls (generate_scaffold) are mocked — no real API calls.
"""

import json
import pytest
from datetime import datetime
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.models import (
    Base, User, Project,
    DOMNode, DOMActivation,
    DCMapping, OrgUnit,
    SKOSInterMapping,
)
from packages.glossary.services import skos_mapping_service as svc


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
    """Minimal seed: user, project, DOM DC, activation, DC mapping, org unit."""
    user = User(
        id=1, username="analyst", display_name="Analyst",
        role="analyst", password_hash="x"
    )
    project = Project(
        id=1, name="Test Project", tenant_id="default",
        owner_id=1,
    )
    # DOM node (Data Capability level L2)
    dom_node = DOMNode(
        id="DC-2.1", level="l2_capability",       # a Data Capability level (the scaffold reads L2 / L3 only)
        label_en="Data Quality Management",
        definition_en="Ensures data meets quality standards.",
    )
    activation = DOMActivation(
        project_id=1, dom_node_id="DC-2.1", active=True
    )
    dc_mapping = DCMapping(
        id=1, project_id=1,
        ou_name="Data Quality & Certification",
        dom_dc_id="DC-2.1",
        coverage="partial", source="manual", status="validated",
        tenant_id="default",
    )
    org_unit = OrgUnit(
        id=1, project_id=1,
        name="Data Office", type="data_office",
    )
    for obj in [user, project, dom_node, activation, dc_mapping, org_unit]:
        db.add(obj)
    db.commit()
    return {"user": user, "project": project, "dom_node": dom_node}


# ── compute_discount ──────────────────────────────────────────────────────────

class TestComputeDiscount:

    def _make_mapping(self, **kwargs):
        """Helper — build a SKOSInterMapping without persisting."""
        defaults = dict(
            id=None, tenant_id="default", project_id=1,
            source_type="dom_node", source_id="DC-2.1", source_label="Data Quality Management",
            target_type="dc_mapping", target_id="1", target_label="Data Quality & Certification",
            relation_type="closeMatch", confidence=0.80, validated=False,
            status="active", phase=1, discount_factor=0.5,
        )
        defaults.update(kwargs)
        m = SKOSInterMapping.__new__(SKOSInterMapping)
        m.__dict__.update(defaults)
        return m

    def test_validated_exact_match(self):
        m = self._make_mapping(validated=True, relation_type="exactMatch")
        assert svc.compute_discount(m) == 1.0

    def test_validated_close_match(self):
        m = self._make_mapping(validated=True, relation_type="closeMatch")
        assert svc.compute_discount(m) == 1.0

    def test_validated_broad_match(self):
        m = self._make_mapping(validated=True, relation_type="broadMatch")
        assert svc.compute_discount(m) == 0.9

    def test_validated_narrow_match(self):
        m = self._make_mapping(validated=True, relation_type="narrowMatch")
        assert svc.compute_discount(m) == 0.9

    def test_validated_related_match(self):
        m = self._make_mapping(validated=True, relation_type="relatedMatch")
        assert svc.compute_discount(m) == 0.85

    def test_unvalidated_phase1(self):
        m = self._make_mapping(validated=False, phase=1, confidence=0.80)
        result = svc.compute_discount(m)
        assert abs(result - 0.48) < 0.001

    def test_unvalidated_phase2(self):
        m = self._make_mapping(validated=False, phase=2, confidence=0.80)
        result = svc.compute_discount(m)
        assert abs(result - 0.64) < 0.001

    def test_rejected_always_zero_point_five(self):
        m = self._make_mapping(status="rejected", validated=True, relation_type="exactMatch")
        assert svc.compute_discount(m) == 0.5

    def test_low_confidence_phase1(self):
        m = self._make_mapping(validated=False, phase=1, confidence=0.60)
        result = svc.compute_discount(m)
        assert abs(result - 0.36) < 0.001


# ── generate_scaffold (mocked LLM) ───────────────────────────────────────────

class TestGenerateScaffold:

    def _mock_response(self, dom_dc_id="DC-2.1"):
        return [
            {
                "dom_dc_id": dom_dc_id,
                "dom_dc_label": "Data Quality Management",
                "mappings": [
                    {
                        "target_type": "dc_mapping",
                        "target_label": "Data Quality & Certification",
                        "relation_type": "closeMatch",
                        "confidence": 0.82,
                        "ai_rationale": "Strong semantic alignment on scope.",
                    },
                    {
                        "target_type": "org_unit",
                        "target_label": "Data Office",
                        "relation_type": "relatedMatch",
                        "confidence": 0.65,
                        "ai_rationale": "Data Office oversees quality programmes.",
                    },
                ],
            }
        ]

    def test_scaffold_creates_records(self, db, seed, monkeypatch):
        def fake_llm(payload, api_key=None, **kwargs):
            return {"content": [{"text": json.dumps(self._mock_response())}]}
        monkeypatch.setattr(
            "packages.glossary.services.skos_mapping_service.llm_call",
            fake_llm,
        )
        result = svc.generate_scaffold(db, project_id=1, api_key="test-key", phase=1)
        assert result["created"] == 2
        assert result["skipped"] == 0
        assert result["errors"] == []

        records = db.query(SKOSInterMapping).filter(SKOSInterMapping.project_id == 1).all()
        assert len(records) == 2

    def test_scaffold_sets_discount_factor(self, db, seed, monkeypatch):
        def fake_llm(payload, api_key=None, **kwargs):
            return {"content": [{"text": json.dumps(self._mock_response())}]}
        monkeypatch.setattr(
            "packages.glossary.services.skos_mapping_service.llm_call",
            fake_llm,
        )
        svc.generate_scaffold(db, project_id=1, api_key="test-key", phase=1)
        close = db.query(SKOSInterMapping).filter(
            SKOSInterMapping.relation_type == "closeMatch"
        ).first()
        # confidence=0.82, phase=1, unvalidated → 0.82 * 0.6 = 0.492
        assert abs(close.discount_factor - 0.492) < 0.001

    def test_scaffold_deduplication(self, db, seed, monkeypatch):
        """Second scaffold run with same targets must not create duplicates."""
        def fake_llm(payload, api_key=None, **kwargs):
            return {"content": [{"text": json.dumps(self._mock_response())}]}
        monkeypatch.setattr(
            "packages.glossary.services.skos_mapping_service.llm_call",
            fake_llm,
        )
        r1 = svc.generate_scaffold(db, project_id=1, api_key="test-key", phase=1)
        r2 = svc.generate_scaffold(db, project_id=1, api_key="test-key", phase=1)
        assert r1["created"] == 2
        assert r2["created"] == 0
        assert r2["skipped"] == 2

    def test_scaffold_no_activations_returns_error(self, db, seed, monkeypatch):
        """If dc_ids filter matches nothing, return graceful error."""
        def fake_llm(payload, api_key=None, **kwargs):
            return {"content": [{"text": "[]"}]}
        monkeypatch.setattr(
            "packages.glossary.services.skos_mapping_service.llm_call",
            fake_llm,
        )
        result = svc.generate_scaffold(
            db, project_id=1, api_key="test-key", phase=2, dc_ids=["DC-99.99"]
        )
        assert result["created"] == 0
        assert len(result["errors"]) > 0

    def test_scaffold_invalid_relation_type_coerced(self, db, seed, monkeypatch):
        """An LLM returning an unknown relation_type is coerced to relatedMatch."""
        bad_response = [
            {
                "dom_dc_id": "DC-2.1",
                "dom_dc_label": "Data Quality Management",
                "mappings": [
                    {
                        "target_type": "dc_mapping",
                        "target_label": "Data Quality & Certification",
                        "relation_type": "weirdMatch",
                        "confidence": 0.70,
                        "ai_rationale": "Invalid relation type from LLM.",
                    }
                ],
            }
        ]
        def fake_llm(payload, api_key=None, **kwargs):
            return {"content": [{"text": json.dumps(bad_response)}]}
        monkeypatch.setattr(
            "packages.glossary.services.skos_mapping_service.llm_call",
            fake_llm,
        )
        result = svc.generate_scaffold(db, project_id=1, api_key="test-key")
        assert result["created"] == 1
        record = db.query(SKOSInterMapping).first()
        assert record.relation_type == "relatedMatch"


# ── arbitrate_mapping ─────────────────────────────────────────────────────────

class TestArbitrateMapping:

    def _create_mapping(self, db, relation_type="closeMatch", confidence=0.80, phase=1):
        m = SKOSInterMapping(
            tenant_id="default", project_id=1,
            source_type="dom_node", source_id="DC-2.1",
            source_label="Data Quality Management",
            target_type="dc_mapping", target_id="1",
            target_label="Data Quality & Certification",
            relation_type=relation_type,
            confidence=confidence,
            validated=False, status="active",
            phase=phase, discount_factor=confidence * 0.6,
        )
        db.add(m)
        db.commit()
        return m

    def test_accept_sets_validated_and_discount(self, db, seed):
        m = self._create_mapping(db)
        updated = svc.arbitrate_mapping(db, mapping_id=m.id, action="accept", user_id=1)
        assert updated.validated is True
        assert updated.validated_by == 1
        assert updated.validated_at is not None
        assert updated.discount_factor == 1.0  # closeMatch validated

    def test_reject_preserves_record(self, db, seed):
        m = self._create_mapping(db)
        updated = svc.arbitrate_mapping(db, mapping_id=m.id, action="reject", user_id=1)
        assert updated.validated is False
        assert updated.status == "rejected"
        assert updated.discount_factor == 0.5
        # Record still in DB
        still_there = db.query(SKOSInterMapping).filter(SKOSInterMapping.id == m.id).first()
        assert still_there is not None

    def test_amend_changes_relation_type(self, db, seed):
        m = self._create_mapping(db, relation_type="closeMatch")
        updated = svc.arbitrate_mapping(
            db, mapping_id=m.id, action="amend", user_id=1,
            relation_type="broadMatch", notes="Scope is slightly broader."
        )
        assert updated.relation_type == "broadMatch"
        assert updated.validated is True
        assert updated.discount_factor == 0.9
        assert updated.notes == "Scope is slightly broader."

    def test_amend_invalid_relation_type_raises(self, db, seed):
        m = self._create_mapping(db)
        with pytest.raises(ValueError, match="Invalid relation_type"):
            svc.arbitrate_mapping(
                db, mapping_id=m.id, action="amend",
                user_id=1, relation_type="weirdMatch"
            )

    def test_defer_adds_note_no_validation(self, db, seed):
        m = self._create_mapping(db, confidence=0.70)
        original_discount = m.discount_factor
        updated = svc.arbitrate_mapping(
            db, mapping_id=m.id, action="defer", user_id=1, notes="Needs domain expert review."
        )
        assert updated.validated is False
        assert updated.notes == "Needs domain expert review."
        # discount unchanged
        assert abs(updated.discount_factor - original_discount) < 0.001

    def test_unknown_mapping_raises(self, db, seed):
        with pytest.raises(ValueError, match="not found"):
            svc.arbitrate_mapping(db, mapping_id=9999, action="accept", user_id=1)

    def test_invalid_action_raises(self, db, seed):
        m = self._create_mapping(db)
        with pytest.raises(ValueError, match="Invalid action"):
            svc.arbitrate_mapping(db, mapping_id=m.id, action="approve", user_id=1)


# ── bulk_arbitrate ────────────────────────────────────────────────────────────

class TestBulkArbitrate:

    def _seed_mappings(self, db):
        confidences = [0.90, 0.82, 0.70, 0.61, 0.45]
        for i, conf in enumerate(confidences):
            m = SKOSInterMapping(
                tenant_id="default", project_id=1,
                source_type="dom_node", source_id="DC-2.1",
                source_label="Data Quality Management",
                target_type="dc_mapping", target_id=str(i),
                target_label=f"Enterprise Concept {i}",
                relation_type="closeMatch",
                confidence=conf, validated=False,
                status="active", phase=1,
                discount_factor=round(conf * 0.6, 4),
            )
            db.add(m)
        db.commit()

    def test_bulk_accept_high_confidence(self, db, seed):
        self._seed_mappings(db)
        result = svc.bulk_arbitrate(
            db, project_id=1, action="accept",
            min_confidence=0.80, max_confidence=1.0, user_id=1,
        )
        assert result["affected_count"] == 2  # 0.90 and 0.82
        accepted = db.query(SKOSInterMapping).filter(
            SKOSInterMapping.validated == True
        ).all()
        assert len(accepted) == 2
        for m in accepted:
            assert m.discount_factor == 1.0

    def test_bulk_reject_low_confidence(self, db, seed):
        self._seed_mappings(db)
        result = svc.bulk_arbitrate(
            db, project_id=1, action="reject",
            min_confidence=0.0, max_confidence=0.50, user_id=1,
        )
        assert result["affected_count"] == 1  # 0.45 only
        rejected = db.query(SKOSInterMapping).filter(
            SKOSInterMapping.status == "rejected"
        ).all()
        assert len(rejected) == 1
        assert rejected[0].discount_factor == 0.5

    def test_bulk_invalid_action_raises(self, db, seed):
        with pytest.raises(ValueError):
            svc.bulk_arbitrate(
                db, project_id=1, action="amend",
                min_confidence=0.0, max_confidence=1.0, user_id=1,
            )


# ── get_coverage ──────────────────────────────────────────────────────────────

class TestGetCoverage:

    def test_coverage_empty(self, db, seed):
        result = svc.get_coverage(db, project_id=1)
        assert len(result) == 1
        assert result[0]["dc_id"] == "DC-2.1"
        assert result[0]["total_mappings"] == 0
        assert result[0]["validated_count"] == 0
        assert result[0]["best_discount"] == 0.5

    def test_coverage_with_validated_mapping(self, db, seed):
        m = SKOSInterMapping(
            tenant_id="default", project_id=1,
            source_type="dom_node", source_id="DC-2.1",
            source_label="Data Quality Management",
            target_type="dc_mapping", target_id="1",
            target_label="Data Quality & Certification",
            relation_type="closeMatch",
            confidence=0.85, validated=True,
            validated_by=1, validated_at=datetime.utcnow(),
            status="active", phase=1, discount_factor=1.0,
        )
        db.add(m)
        db.commit()
        result = svc.get_coverage(db, project_id=1)
        assert result[0]["validated_count"] == 1
        assert result[0]["coverage_pct"] == 100
        assert result[0]["best_discount"] == 1.0

    def test_coverage_excludes_rejected(self, db, seed):
        for label, status in [("A", "active"), ("B", "rejected")]:
            db.add(SKOSInterMapping(
                tenant_id="default", project_id=1,
                source_type="dom_node", source_id="DC-2.1",
                source_label="DQ", target_type="dc_mapping",
                target_id="1", target_label=label,
                relation_type="closeMatch",
                confidence=0.80, validated=False,
                status=status, phase=1, discount_factor=0.48,
            ))
        db.commit()
        result = svc.get_coverage(db, project_id=1)
        assert result[0]["total_mappings"] == 1  # rejected excluded


# ── get_spotlight_candidates ──────────────────────────────────────────────────

class TestGetSpotlightCandidates:

    def test_no_candidates_when_no_signals(self, db, seed):
        db.add(SKOSInterMapping(
            tenant_id="default", project_id=1,
            source_type="dom_node", source_id="DC-2.1",
            source_label="DQ", target_type="dc_mapping",
            target_id="1", target_label="DQ Enterprise",
            relation_type="closeMatch",
            confidence=0.60, validated=False,
            status="active", phase=1, discount_factor=0.36,
        ))
        db.commit()
        # No signals → does not meet min_signals=2 threshold
        result = svc.get_spotlight_candidates(db, project_id=1)
        assert result == []

    def test_low_discount_dc_not_returned_without_enough_signals(self, db, seed):
        """DC has low discount but only 1 signal — not a spotlight candidate."""
        from core.models import Signal, AnalysisRun
        run = AnalysisRun(
            id=1, project_id=1, run_number=1, launched_by=1,
            status="completed", document_ids="[]"
        )
        db.add(run)
        db.flush()
        db.add(Signal(
            analysis_run_id=1, project_id=1,
            description="Single signal",
            ppsd_dimension="data", dc_anchor_id="DC-2.1",
            status="validated", direction="degradation",
            temporality="present", motivation="risk",
            ai_confidence="high",
        ))
        db.add(SKOSInterMapping(
            tenant_id="default", project_id=1,
            source_type="dom_node", source_id="DC-2.1",
            source_label="DQ", target_type="dc_mapping",
            target_id="1", target_label="DQ Enterprise",
            relation_type="closeMatch",
            confidence=0.60, validated=False,
            status="active", phase=1, discount_factor=0.36,
        ))
        db.commit()
        result = svc.get_spotlight_candidates(db, project_id=1, min_signals=2)
        assert result == []


# ── 15 Dec 2026: one call for the whole taxonomy was cut at the output limit and created nothing ────────────

class TestScaffoldBatches:

    def test_a_cut_answer_keeps_its_complete_objects(self):
        whole = json.dumps([{"dom_dc_id": "A", "mappings": [{"target_label": "x"}]},
                            {"dom_dc_id": "B", "mappings": [{"target_label": "y"}]}])
        cut = whole[:whole.index('"B"') + 12]
        assert [d["dom_dc_id"] for d in svc._parse_dc_results(cut)] == ["A"]
        assert [d["dom_dc_id"] for d in svc._parse_dc_results("```json\n" + whole + "\n```")] == ["A", "B"]
        assert svc._parse_dc_results("no json here") is None

    def test_the_dcs_are_sent_in_batches(self, db, seed, monkeypatch):
        sizes = []

        def fake_llm(payload, api_key=None, **kwargs):
            prompt = payload["messages"][0]["content"]
            sizes.append(prompt.count('"definition"'))
            return {"content": [{"text": "[]"}]}
        monkeypatch.setattr("packages.glossary.services.skos_mapping_service.llm_call", fake_llm)
        monkeypatch.setattr(svc, "SCAFFOLD_BATCH", 1)
        result = svc.generate_scaffold(db, project_id=1, api_key="k", phase=1)
        assert sizes and all(n == 1 for n in sizes) and result["processed"] == len(sizes)

    def test_unreadable_answers_are_reported(self, db, seed, monkeypatch):
        monkeypatch.setattr("packages.glossary.services.skos_mapping_service.llm_call",
                            lambda payload, api_key=None, **kw: {"content": [{"text": '[{"dom_dc_id": "DC-2.1", "map'}]})
        result = svc.generate_scaffold(db, project_id=1, api_key="k", phase=1)
        assert result["created"] == 0 and "could not be read" in result["errors"][0]
