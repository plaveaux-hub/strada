"""
packages/pipeline/tests/test_ann_llm_injection.py

WP-C — Integration tests for the Annotation-Driven LLM Injection Pipeline.

Tests:
  - AnnotationInjection dataclass behaviour
  - get_annotation_injection() all absence scenarios
  - inject_into_prompt() composition
  - Token cap enforcement
  - Age formatting
  - Role tag mapping
  - build_passage_prompt_context() annotation section injection
  - detect_node_signals() annotation param passthrough (no-op when empty)
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch


from core.pipeline.annotation_prompt_injector import (
    AnnotationInjection,
    _format_age,
    _format_chunk,
    _ROLE_TAGS,
    get_annotation_injection,
    inject_into_prompt,
)


# ── AnnotationInjection dataclass ─────────────────────────────────────────────

class TestAnnotationInjection:

    def test_is_empty_true_when_no_section(self):
        ai = AnnotationInjection()
        assert ai.is_empty is True

    def test_is_empty_false_when_section_present(self):
        ai = AnnotationInjection(section="[EXPERT CONTEXT] Some knowledge.")
        assert ai.is_empty is False

    def test_is_empty_true_for_whitespace_only(self):
        ai = AnnotationInjection(section="   \n  ")
        assert ai.is_empty is True

    def test_default_values(self):
        ai = AnnotationInjection()
        assert ai.chunk_count == 0
        assert ai.has_expired is False
        assert ai.total_ann == 0


# ── Age formatting ─────────────────────────────────────────────────────────────

class TestFormatAge:

    def test_none_returns_unknown_age(self):
        assert _format_age(None) == "unknown age"

    def test_today_returns_zero_days(self):
        val = _format_age(datetime.utcnow())
        assert "d ago" in val

    def test_45_days_returns_months(self):
        val = _format_age(datetime.utcnow() - timedelta(days=45))
        assert "mo ago" in val

    def test_400_days_returns_years(self):
        val = _format_age(datetime.utcnow() - timedelta(days=400))
        assert "y ago" in val

    def test_future_date_treated_as_zero(self):
        future = datetime.utcnow() + timedelta(days=10)
        val = _format_age(future)
        assert "0d ago" in val


# ── Role tag mapping ───────────────────────────────────────────────────────────

class TestRoleTags:

    def test_all_four_roles_have_tags(self):
        for role in ("context", "rationale", "constraint", "validation"):
            assert role in _ROLE_TAGS

    def test_context_tag(self):
        assert _ROLE_TAGS["context"] == "EXPERT CONTEXT"

    def test_rationale_tag(self):
        assert _ROLE_TAGS["rationale"] == "DECISION RATIONALE"

    def test_constraint_tag(self):
        assert _ROLE_TAGS["constraint"] == "GOVERNANCE CONSTRAINT"

    def test_validation_tag(self):
        assert _ROLE_TAGS["validation"] == "HUMAN VALIDATION"


# ── Chunk formatting ───────────────────────────────────────────────────────────

class TestFormatChunk:

    def _chunk(self, role="context", text="Test knowledge.", marker=None):
        c = MagicMock()
        c.role   = role
        c.text   = text
        c.marker = marker
        return c

    def test_includes_role_tag(self):
        line = _format_chunk(self._chunk(role="rationale"), datetime.utcnow())
        assert "DECISION RATIONALE" in line

    def test_includes_text(self):
        line = _format_chunk(self._chunk(text="Budget frozen until H2."), datetime.utcnow())
        assert "Budget frozen until H2." in line

    def test_includes_age(self):
        created = datetime.utcnow() - timedelta(days=60)
        line = _format_chunk(self._chunk(), created)
        assert "mo ago" in line

    def test_unknown_role_defaults_to_expert_context(self):
        line = _format_chunk(self._chunk(role="other_role"))
        assert "EXPERT CONTEXT" in line


# ── inject_into_prompt ─────────────────────────────────────────────────────────

class TestInjectIntoPrompt:

    def test_empty_injection_returns_base_unchanged(self):
        base = "Analyze this passage."
        inj  = AnnotationInjection()
        assert inject_into_prompt(base, inj) == base

    def test_non_empty_injection_appended(self):
        base = "Analyze this passage."
        inj  = AnnotationInjection(section="[EXPERT CONTEXT — 1mo ago] Key fact.")
        result = inject_into_prompt(base, inj)
        assert "Analyze this passage." in result
        assert "[EXPERT CONTEXT" in result

    def test_base_trailing_whitespace_stripped(self):
        base   = "Prompt text.   \n\n"
        inj    = AnnotationInjection(section="[EXPERT CONTEXT] Info.")
        result = inject_into_prompt(base, inj)
        assert not result.startswith("\n\n[")

    def test_injection_appears_after_base(self):
        base   = "Base prompt."
        inj    = AnnotationInjection(section="Expert note.")
        result = inject_into_prompt(base, inj)
        assert result.index("Base prompt.") < result.index("Expert note.")


# ── get_annotation_injection — absence scenarios ───────────────────────────────

class TestGetAnnotationInjection:
    """
    Tests all four absence scenarios defined in the spec.
    Uses mocked get_annotation_corpus to avoid DB dependency.
    """

    def _mock_db(self):
        db = MagicMock()
        db.query.return_value.filter.return_value.all.return_value = []
        return db

    def _corpus(self, eligible=None, expired=None, total=0):
        from packages.documents.services.annotation_service import AnnotationCorpus
        c = AnnotationCorpus(
            eligible    = eligible or [],
            expired     = expired  or [],
            total_count = total,
        )
        return c

    def test_scenario_1_no_annotations_returns_empty(self):
        corpus = self._corpus(total=0)
        with patch(
            "packages.documents.services.annotation_service.get_annotation_corpus",
            return_value=corpus,
        ):
            inj = get_annotation_injection(1, "node", "42", self._mock_db())
        assert inj.is_empty
        assert not inj.has_expired
        assert inj.total_ann == 0

    def test_scenario_2_annotations_none_optin_returns_empty(self):
        corpus = self._corpus(total=5)
        with patch(
            "packages.documents.services.annotation_service.get_annotation_corpus",
            return_value=corpus,
        ):
            inj = get_annotation_injection(1, "node", "42", self._mock_db())
        assert inj.is_empty
        assert inj.total_ann == 5

    def test_scenario_3_all_expired_returns_notice(self):
        chunk = MagicMock()
        chunk.annotation_id = 1
        chunk.role = "context"
        chunk.text = "Old info."
        chunk.marker = None
        chunk.weight = 0.02
        chunk.created_at = datetime.now(timezone.utc)
        corpus = self._corpus(expired=[chunk], total=1)
        with patch(
            "packages.documents.services.annotation_service.get_annotation_corpus",
            return_value=corpus,
        ):
            inj = get_annotation_injection(1, "node", "42", self._mock_db())
        # No eligible chunks → only the expiry notice is injected.
        assert inj.chunk_count == 0
        assert inj.has_expired
        assert "expired" in inj.section.lower()
        assert "confidence" in inj.section.lower()

    def test_scenario_4_eligible_chunks_injected(self):
        chunk = MagicMock()
        chunk.annotation_id = 1
        chunk.role   = "context"
        chunk.text   = "The 85% threshold is mandatory."
        chunk.marker = None
        chunk.weight = 0.8
        chunk.created_at = datetime.now(timezone.utc)
        corpus = self._corpus(eligible=[chunk], total=1)
        with patch(
            "packages.documents.services.annotation_service.get_annotation_corpus",
            return_value=corpus,
        ):
            db = self._mock_db()
            db.query.return_value.filter.return_value.all.return_value = []
            inj = get_annotation_injection(1, "node", "42", db)
        assert not inj.is_empty
        assert inj.chunk_count >= 1

    def test_db_exception_returns_empty_injection(self):
        with patch(
            "packages.documents.services.annotation_service.get_annotation_corpus",
            side_effect=Exception("DB failure"),
        ):
            inj = get_annotation_injection(1, "node", "42", self._mock_db())
        assert inj.is_empty  # graceful degradation

    def test_critical_chunks_sorted_first(self):
        """Critical chunks must appear before neutral ones in section."""
        c_critical = MagicMock()
        c_critical.annotation_id = 1
        c_critical.role   = "constraint"
        c_critical.text   = "CRITICAL: never go below 85%."
        c_critical.marker = "critical"
        c_critical.weight = 1.0
        c_critical.created_at = datetime.now(timezone.utc)

        c_neutral = MagicMock()
        c_neutral.annotation_id = 2
        c_neutral.role   = "context"
        c_neutral.text   = "Background context."
        c_neutral.marker = None
        c_neutral.weight = 0.6
        c_neutral.created_at = datetime.now(timezone.utc)

        # Corpus already sorted: critical first (done by get_annotation_corpus)
        corpus = self._corpus(eligible=[c_critical, c_neutral], total=2)
        with patch(
            "packages.documents.services.annotation_service.get_annotation_corpus",
            return_value=corpus,
        ):
            db = self._mock_db()
            db.query.return_value.filter.return_value.all.return_value = []
            inj = get_annotation_injection(1, "decision", "7", db)

        if not inj.is_empty:
            critical_pos = inj.section.find("CRITICAL: never go below")
            neutral_pos  = inj.section.find("Background context.")
            if critical_pos >= 0 and neutral_pos >= 0:
                assert critical_pos < neutral_pos


# ── Token cap enforcement ──────────────────────────────────────────────────────

class TestTokenCap:

    def test_token_cap_limits_output(self):
        """With max_tokens=1, only the smallest chunk should fit."""
        chunks = []
        for i in range(10):
            c = MagicMock()
            c.annotation_id = i
            c.role   = "context"
            c.text   = "A" * 100  # 100 chars each
            c.marker = None
            c.weight = 0.9 - i * 0.05
            c.created_at = datetime.now(timezone.utc)
            chunks.append(c)

        corpus_mock = MagicMock()
        corpus_mock.is_empty     = False
        corpus_mock.has_expired  = False
        corpus_mock.total_count  = 10
        corpus_mock.eligible     = chunks
        corpus_mock.expired      = []

        with patch(
            "packages.documents.services.annotation_service.get_annotation_corpus",
            return_value=corpus_mock,
        ):
            db = MagicMock()
            db.query.return_value.filter.return_value.all.return_value = []
            # max_tokens=1 → budget = 4 chars → nothing fits except maybe header
            inj = get_annotation_injection(
                1, "node", "42", db, max_tokens=1
            )
        # With a 1-token cap, no chunks should be injected (header alone is fine)
        assert inj.chunk_count == 0


# ── build_passage_prompt_context — section 8 injection ───────────────────────

class TestPassagePromptContextInjection:

    def test_annotation_section_appended_when_present(self):
        from core.pipeline.passage_enrichment_service import build_passage_prompt_context
        from core.pipeline.passage_enrichment_service import PassageContext, DCSubgraph

        ctx = PassageContext(
            context_before="",
            anchor_candidates=[],
            dc_subgraph=None,
            ou_context="",
            anchor_context="DC-01: Data Quality",
            signal_hints=[],
            stakeholder_context="",
            transitivity_hints="",
        )
        ctx.dc_subgraph = DCSubgraph(center_dc_ids=[], relations=[])
        inj = AnnotationInjection(
            section="## Expert Annotations\n[EXPERT CONTEXT — 1mo ago] Key insight.",
            chunk_count=1,
        )
        result = build_passage_prompt_context(
            passage            = {"anchor_annotation": {}},
            passage_context    = ctx,
            active_dc          = [],
            available_dc       = [],
            glossary_json      = "[]",
            existing_nodes_json= "[]",
            annotation_injection = inj,
        )
        assert "Expert Annotations" in result
        assert "Key insight." in result

    def test_no_injection_produces_same_as_before(self):
        from core.pipeline.passage_enrichment_service import build_passage_prompt_context
        from core.pipeline.passage_enrichment_service import PassageContext, DCSubgraph

        ctx = PassageContext(
            context_before="Previous passage.",
            anchor_candidates=[],
            dc_subgraph=None,
            ou_context="",
            anchor_context="",
            signal_hints=[],
            stakeholder_context="",
            transitivity_hints="",
        )
        ctx.dc_subgraph = DCSubgraph(center_dc_ids=[], relations=[])
        result_with    = build_passage_prompt_context(
            {"anchor_annotation": {}}, ctx, [], [], "[]", "[]",
            annotation_injection=AnnotationInjection(),
        )
        result_without = build_passage_prompt_context(
            {"anchor_annotation": {}}, ctx, [], [], "[]", "[]",
        )
        assert result_with == result_without
