"""
Tests for core.pipeline.passage_enrichment_service

Covers: build_ou_index (structure + SQL), enrich_passage stub,
build_passage_prompt_context stub. 12 tests.

DB-dependent tests use an in-memory SQLite database.
"""

import pytest
from unittest.mock import MagicMock
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from core.pipeline.passage_enrichment_service import (
    build_ou_index,
    enrich_passage,
    build_passage_prompt_context,
    OUIndex,
    PassageContext,
    DCSubgraph,
)


# ── In-memory DB fixture ──────────────────────────────────────────────────────

@pytest.fixture
def db():
    """Minimal in-memory SQLite session with necessary tables."""
    engine = create_engine("sqlite:///:memory:")
    from core.models import Base
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session


@pytest.fixture
def project_with_ou(db):
    """Project with one OrgUnit and one DCMapping."""
    from core.models import Project, OrgUnit, DCMapping
    import datetime

    proj = Project(
        name="Test Project",
        client="ACME",
        created_at=datetime.datetime.utcnow(),
    )
    db.add(proj)
    db.flush()

    ou = OrgUnit(
        project_id=proj.id,
        name="Direction des Données",
        type="department",
    )
    db.add(ou)
    db.flush()

    # Minimal DCMapping — ou_name must match OrgUnit.name
    mapping = DCMapping(
        project_id=proj.id,
        ou_name="Direction des Données",
        dom_dc_id="DC-Data-Quality",
        coverage="partial",
        status="validated",
    )
    db.add(mapping)
    db.flush()

    return {"project_id": proj.id, "ou_id": ou.id, "mapping_id": mapping.id}


# ── build_ou_index ────────────────────────────────────────────────────────────

class TestBuildOUIndex:
    def test_returns_ouindex_type(self, db, project_with_ou):
        result = build_ou_index(db, project_with_ou["project_id"])
        assert isinstance(result, OUIndex)

    def test_ou_by_name_populated(self, db, project_with_ou):
        result = build_ou_index(db, project_with_ou["project_id"])
        assert "direction des données" in result.ou_by_name

    def test_dom_dc_by_mapping_populated(self, db, project_with_ou):
        result = build_ou_index(db, project_with_ou["project_id"])
        assert project_with_ou["mapping_id"] in result.dom_dc_by_mapping
        assert result.dom_dc_by_mapping[project_with_ou["mapping_id"]] == "DC-Data-Quality"

    def test_empty_index_for_unknown_project(self, db):
        result = build_ou_index(db, project_id=99999)
        assert isinstance(result, OUIndex)
        assert result.ou_by_name == {}
        assert result.dom_dc_by_mapping == {}

    def test_dc_neighbors_is_dict(self, db, project_with_ou):
        result = build_ou_index(db, project_with_ou["project_id"])
        assert isinstance(result.dc_neighbors, dict)

    def test_no_exception_on_db_error(self):
        """build_ou_index must never raise."""
        bad_db = MagicMock()
        bad_db.query.side_effect = Exception("DB connection lost")
        result = build_ou_index(bad_db, project_id=1)
        assert isinstance(result, OUIndex)


# ── enrich_passage (Phase D stub) ────────────────────────────────────────────

class TestEnrichPassage:
    def _ou_index(self):
        return OUIndex(
            ou_by_name={}, osu_by_name={},
            dc_mappings_by_ou={}, dom_dc_by_mapping={}, dc_neighbors={},
        )

    def test_returns_passage_context(self):
        passage = {"content": "Test passage.", "context_before": "Previous."}
        result = enrich_passage(passage, self._ou_index(), [])
        assert isinstance(result, PassageContext)

    def test_context_before_preserved(self):
        passage = {"content": "Test.", "context_before": "Previous context text."}
        result = enrich_passage(passage, self._ou_index(), [])
        assert result.context_before == "Previous context text."

    def test_stub_returns_empty_candidates(self):
        passage = {"content": "Direction des Données manages data quality.", "context_before": ""}
        result = enrich_passage(passage, self._ou_index(), [])
        assert isinstance(result.anchor_candidates, list)

    def test_stub_returns_dc_subgraph(self):
        passage = {"content": "Data governance.", "context_before": ""}
        result = enrich_passage(passage, self._ou_index(), [])
        assert isinstance(result.dc_subgraph, DCSubgraph)
        assert isinstance(result.dc_subgraph.center_dc_ids, list)
        assert isinstance(result.dc_subgraph.relations, list)


# ── build_passage_prompt_context (Phase D stub) ───────────────────────────────

class TestBuildPassagePromptContext:
    def test_stub_returns_string(self):
        passage = {"content": "Test.", "context_before": ""}
        ctx = PassageContext(
            context_before="",
            anchor_candidates=[],
            dc_subgraph=DCSubgraph(center_dc_ids=[], relations=[]),
            ou_context="",
        )
        result = build_passage_prompt_context(passage, ctx, [], [], "{}", "[]")
        assert isinstance(result, str)

    def test_stub_returns_empty_string(self):
        """Phase D stub — caller falls back to existing prompt when empty."""
        passage = {"content": "Test.", "context_before": ""}
        ctx = PassageContext(
            context_before="", anchor_candidates=[], dc_subgraph=DCSubgraph([], []),
            ou_context="", anchor_context="", signal_hints=[],
            stakeholder_context="", transitivity_hints=""
        )
        result = build_passage_prompt_context(passage, ctx, [], [], "{}", "[]")
        # Empty PassageContext → no enrichment → empty string
        assert result == ""


# ── Phase D tests (v0.44-revised) ────────────────────────────────────────────

def _make_empty_index():
    return OUIndex(
        ou_by_name={}, osu_by_name={},
        dc_mappings_by_ou={}, dom_dc_by_mapping={}, dc_neighbors={},
    )


def _make_full_ctx(**kwargs) -> PassageContext:
    defaults = dict(
        context_before="", anchor_candidates=[], dc_subgraph=DCSubgraph([], []),
        ou_context="", anchor_context="", signal_hints=[],
        stakeholder_context="", transitivity_hints="",
    )
    defaults.update(kwargs)
    return PassageContext(**defaults)


class TestEnrichPassagePhaseD:
    def test_anchor_context_populated_from_annotation(self):
        """enrich_passage builds anchor_context from anchor_annotation People dimension."""
        passage = {
            "content": "Le Data Steward a démissionné.",
            "context_before": "Contexte précédent.",
            "ou_mentions": [],
            "anchor_annotation": {
                "primary_entity": "dc",
                "primary_dimension": "people",
                "secondary_entities": [],
                "has_data_office_budget": False,
                "has_data_office_roadmap": False,
                "has_formal_decision": False,
                "stakeholder_events": [{"name": "Jean Martin", "verb": "démissionné"}],
                "ou_mentions": [],
                "confidence": 0.75,
                "evidence_tokens": ["steward"],
            },
        }
        ctx = enrich_passage(passage, _make_empty_index(), [])
        assert "DC" in ctx.anchor_context or "people" in ctx.anchor_context.lower()
        assert ctx.context_before == "Contexte précédent."

    def test_stakeholder_context_populated_from_events(self):
        """enrich_passage builds stakeholder_context when stakeholder events present."""
        passage = {
            "content": "Marie Dupont a quitté son poste de Data Owner.",
            "context_before": "",
            "ou_mentions": [],
            "anchor_annotation": {
                "primary_entity": "dc",
                "primary_dimension": "people",
                "secondary_entities": [],
                "has_data_office_budget": False,
                "has_data_office_roadmap": False,
                "has_formal_decision": False,
                "stakeholder_events": [{"name": "Marie Dupont", "verb": "quitté"}],
                "ou_mentions": [],
                "confidence": 0.8,
                "evidence_tokens": [],
            },
        }
        ctx = enrich_passage(passage, _make_empty_index(), [])
        assert "Marie Dupont" in ctx.stakeholder_context

    def test_signal_hints_for_data_office_budget(self):
        """enrich_passage populates signal_hints when Data Office budget detected."""
        passage = {
            "content": "Le budget Data Office est réduit.",
            "context_before": "",
            "ou_mentions": [],
            "anchor_annotation": {
                "primary_entity": "dc",
                "primary_dimension": "budget",
                "secondary_entities": [],
                "has_data_office_budget": True,
                "has_data_office_roadmap": False,
                "has_formal_decision": False,
                "stakeholder_events": [],
                "ou_mentions": [],
                "confidence": 0.65,
                "evidence_tokens": [],
            },
        }
        ctx = enrich_passage(passage, _make_empty_index(), [])
        assert len(ctx.signal_hints) >= 1
        assert any("Budget" in h or "budget" in h for h in ctx.signal_hints)

    def test_transitivity_hints_for_re_entity(self):
        """enrich_passage populates transitivity_hints when RE entity detected."""
        passage = {
            "content": "L'initiative de certification est livrée.",
            "context_before": "",
            "ou_mentions": [],
            "anchor_annotation": {
                "primary_entity": "re",
                "primary_dimension": None,
                "secondary_entities": [],
                "has_data_office_budget": False,
                "has_data_office_roadmap": False,
                "has_formal_decision": False,
                "stakeholder_events": [],
                "ou_mentions": [],
                "confidence": 0.6,
                "evidence_tokens": [],
            },
        }
        ctx = enrich_passage(passage, _make_empty_index(), [])
        assert "RE" in ctx.transitivity_hints or "DC-RE" in ctx.transitivity_hints


class TestBuildPassagePromptContextPhaseD:
    def test_anchor_section_emitted_when_confidence_ok(self):
        """Section 2 (anchor) is emitted when anchor_context is set."""
        passage = {"content": "Test.", "context_before": "", "anchor_annotation": {}}
        ctx = _make_full_ctx(anchor_context="DC / People (confidence: 80%)")
        result = build_passage_prompt_context(passage, ctx, [], [], "{}", "[]")
        assert "DC / People" in result
        assert "STRADA anchor" in result

    def test_ascending_dependency_note_in_dc_subgraph_section(self):
        """Section 7 must contain the ascending dependency direction note."""
        passage = {"content": "Test.", "context_before": "", "anchor_annotation": {}}
        subgraph = DCSubgraph(
            center_dc_ids=["DC-Data-Quality"],
            relations=[{"from_dc": "DC-Data-Quality", "to_dc": "DC-Predictive",
                        "relation_type": "feeds", "weight": 3, "direction": "unidirectional"}]
        )
        ctx = _make_full_ctx(dc_subgraph=subgraph)
        result = build_passage_prompt_context(passage, ctx, [], [], "{}", "[]")
        # Must contain the ascending impact clarification
        assert "ASCENDING" in result or "ascending" in result
        assert "BT" in result or "Business Target" in result

    def test_no_section_emitted_when_all_empty(self):
        """Returns empty string when PassageContext has no enrichment."""
        passage = {"content": "Test.", "context_before": "", "anchor_annotation": {}}
        ctx = _make_full_ctx()
        result = build_passage_prompt_context(passage, ctx, [], [], "{}", "[]")
        assert result == ""
